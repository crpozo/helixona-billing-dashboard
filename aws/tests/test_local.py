"""Tests for the two functions, run on a laptop against a pretend AWS (moto). No AWS account is touched.

    python3 -m pip install moto openpyxl boto3
    python3 -m unittest discover -s aws/tests -v

The reports used here are made up (aws/tests/fixtures.py), and so are the accounts (aws/tests/fake_directory.py).
The figures the dashboard starts from are the repository's own data.js and checks.js, which hold totals only.
"""
import urllib.parse
import base64, datetime, gzip, importlib, importlib.util, json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__)); AWS_DIR = os.path.dirname(HERE); REPO = os.path.dirname(AWS_DIR)
TMP = tempfile.mkdtemp(prefix="hx-test-")
BUCKET = "helixona-dashboard-data-000000000000"
sys.path[:0] = [HERE, os.path.join(AWS_DIR, "site"), os.path.join(AWS_DIR, "pipeline"), os.path.join(AWS_DIR, "shared")]
import fake_directory, fixtures

os.environ.update(DATA_BUCKET=BUCKET, WORK_DIR=os.path.join(TMP, "work"), SCRIPTS_DIR=os.path.join(REPO, "scripts"),
                  AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_DEFAULT_REGION="us-west-2", AWS_REGION="us-west-2",
                  SES_FROM="reports@example.com", SES_REGION="us-west-2", ALERT_TO="", LOCK_WAIT_SECONDS="0",
                  HELIXONA_REPORT_TO="one@example.com, two@example.com", HELIXONA_DASHBOARD_URL="https://dashboard.example.com/",
                  SITE_URL="https://dashboard.example.com", AUTH_POOL_ID=fake_directory.POOL, AUTH_POOL_REGION="us-east-1", AUTH_CLIENT_ID=fake_directory.CLIENT,
                  ALLOWED_GROUPS="dashboard", FINANCE_GROUPS="finance", SESSION_TABLE="helixona-dashboard-sessions", SESSION_IDLE_SECONDS="900", SESSION_ABSOLUTE_SECONDS="28800",
                  SESSION_RECHECK_SECONDS="600", SIGN_IN_SECRET_ID="helixona-dashboard/sign-in", SESSION_TRUST_DAYS="0",
                  CONNECT_PREFIX="helixona-dashboard/connect-", PIPELINE_FUNCTION="helixona-dashboard-pipeline")
for k in ("AWS_SESSION_TOKEN", "AWS_PROFILE", "S3_ENDPOINT_URL", "DYNAMODB_ENDPOINT_URL", "COGNITO_ENDPOINT_URL", "SECRETS_ENDPOINT_URL", "CHECKS_FEED_URL", "INSECURE_COOKIES"): os.environ.pop(k, None)

import boto3
from moto import mock_aws

GOOD = "Correct-Horse-9!"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod


def body(resp, gz=False):
    raw = base64.b64decode(resp["body"]); return gzip.decompress(raw) if gz else raw


def raw(resp):
    b = body(resp); return b if isinstance(b, bytes) else str(b).encode()


def js(text, var):
    text = text if isinstance(text, str) else text.decode(); i = text.index(var + " = ") + len(var) + 3
    return json.loads(text[i:text.rindex(";")])


class Base(unittest.TestCase):
    def setUp(self):
        self.mock = mock_aws(); self.mock.start()
        self.s3 = boto3.client("s3", region_name="us-west-2")
        self.s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "us-west-2"})
        for f in ("index.html", "data.js", "checks.js", "finance.js", "inquiries.js"):
            self.s3.upload_file(os.path.join(REPO, f), BUCKET, "site/" + f)
        self.s3.upload_file(os.path.join(AWS_DIR, "upload.html"), BUCKET, "site/upload.html")
        for root, _, names in os.walk(os.path.join(AWS_DIR, "public")):
            for n in names:
                full = os.path.join(root, n); self.s3.upload_file(full, BUCKET, "site/public/" + os.path.relpath(full, os.path.join(AWS_DIR, "public")))
        self.ddb = boto3.client("dynamodb", region_name="us-west-2")
        self.ddb.create_table(TableName="helixona-dashboard-sessions", BillingMode="PAY_PER_REQUEST",
                              AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}], KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
        boto3.client("secretsmanager", region_name="us-west-2").create_secret(Name="helixona-dashboard/sign-in", SecretString=json.dumps({"clientSecret": fake_directory.SECRET}))
        import auth, connections, pulls
        self.auth = importlib.reload(auth)                      # fresh clients inside the pretend AWS, fresh settings
        self.conn = importlib.reload(connections); self.pulls = importlib.reload(pulls)
        self.web = []; self.conn.http = lambda *a, **k: self.fake_web(*a, **k)      # QuickBooks and Microsoft are stand-ins too
        self.directory = fake_directory.Directory()
        self.auth.IDP = self.auth.ADMIN = self.directory        # the accounts directory is the stand-in
        self.clock = [1_800_000_000]; self.auth.now = lambda: self.clock[0]
        self.site = load("site_handler", os.path.join(AWS_DIR, "site", "handler.py"))
        self.pipe = load("pipeline_handler", os.path.join(AWS_DIR, "pipeline", "handler.py"))
        self.files = os.path.join(TMP, "files"); shutil.rmtree(self.files, ignore_errors=True); os.makedirs(self.files)
        self.cookie = None; self.trust = None

    def tearDown(self):
        self.mock.stop()

    # ---- a small browser (keeps the session and the trusted-browser cookies, like a real one) ----
    def jar(self):
        return "; ".join(c for c in (self.cookie, self.trust) if c)

    def apply(self, resp):
        for sc in resp["multiValueHeaders"].get("Set-Cookie", []):
            name = sc.split("=", 1)[0]; value = None if "Max-Age=0" in sc else sc.split(";")[0]
            if "hx_dash" in name: self.cookie = value
            elif "hx_trust" in name: self.trust = value

    def get(self, path, query=None, headers=None, method="GET", cookie="session"):
        """One request the way the load balancer delivers it (every header and parameter as a list)."""
        h = {"x-forwarded-for": "198.51.100.7, 203.0.113.9", **(headers or {})}
        if cookie == "session":
            if self.jar(): h["cookie"] = self.jar()
        elif cookie is not None: h["cookie"] = cookie
        r = self.site.handler({"httpMethod": method, "path": path, "multiValueQueryStringParameters": {k: [v] for k, v in (query or {}).items()},
                               "multiValueHeaders": {k: [v] for k, v in h.items()}})
        self.apply(r)
        return r

    def post(self, path, payload, headers=None, ip="203.0.113.9"):
        h = {"x-requested-with": "helixona", "content-type": "application/json", "origin": "https://dashboard.example.com", "x-forwarded-for": ip, **(headers or {})}
        if self.jar(): h["cookie"] = self.jar()
        r = self.site.handler({"httpMethod": "POST", "path": path, "body": json.dumps(payload), "isBase64Encoded": False,
                               "multiValueQueryStringParameters": {}, "multiValueHeaders": {k: [v] for k, v in h.items()}})
        set_cookie = r["multiValueHeaders"].get("Set-Cookie"); self.apply(r)
        return r["statusCode"], json.loads(body(r)), (set_cookie or [None])[0]

    def sign_in(self, email="karina@example.com", password=GOOD, code=fake_directory.CODE):
        status, out, _ = self.post("/api/auth/password/signin", {"email": email, "password": password})
        if status == 200 and out.get("challenge") == "MFA":
            status, out, _ = self.post("/api/auth/password/challenge", {"email": email, "session": out["session"], "challenge": "MFA", "code": code})
        return status, out

    def fake_web(self, method, url, headers=None, form=None, timeout=20):
        raise AssertionError(f"unexpected request to {url}")

    def secret(self, service, value=None):
        sm = boto3.client("secretsmanager", region_name="us-west-2"); name = "helixona-dashboard/connect-" + service
        if value is None: return json.loads(sm.get_secret_value(SecretId=name)["SecretString"])
        try: sm.create_secret(Name=name, SecretString=json.dumps(value))
        except sm.exceptions.ResourceExistsException: sm.put_secret_value(SecretId=name, SecretString=json.dumps(value))

    def drop(self, local, name, by="tester@example.com"):
        """What the upload page does: put a file in the inbox."""
        self.s3.upload_file(local, BUCKET, "inbox/20261201T100000_" + name, ExtraArgs={"Metadata": {"uploaded-by": by}})

    def keys(self, prefix):
        return [o["Key"] for o in self.s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", [])]

    def read(self, key):
        return self.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()

    def upload_event(self):
        return {"Records": [{"eventSource": "aws:s3"}]}


PROTECTED = ("/data.js", "/checks.js", "/index.html", "/upload.html", "/private/worklist.xlsx", "/reports/weekly_2026-11-23.html", "/api/status",
             "/api/upload-url", "/api/me", "/site/index.html", "/inbox/x.xlsx", "/current/claims.xlsx", "/status.json", "/anything-else.js")


class NobodyGetsInWithoutSigningIn(Base):
    def test_every_page_and_file_is_closed(self):
        self.s3.put_object(Bucket=BUCKET, Key="private/worklist.xlsx", Body=b"patient detail")
        for path in PROTECTED:
            r = self.get(path, {"name": "a.xlsx"})
            self.assertIn(r["statusCode"], (302, 401), path)
            self.assertNotIn(b"BILLING_DATA", body(r), path); self.assertNotIn(b"patient detail", body(r), path)
            if r["statusCode"] == 302: self.assertTrue(r["multiValueHeaders"]["Location"][0].startswith("/login"), path)
        self.assertEqual(self.get("/")["multiValueHeaders"]["Location"], ["/login"])
        self.assertEqual(self.get("/upload")["multiValueHeaders"]["Location"], ["/login?next=%2Fupload"])
        self.assertEqual(self.get("/api/auth/session")["statusCode"], 401)

    def test_a_made_up_or_altered_cookie_is_worthless(self):
        self.sign_in(); real = self.cookie
        name, value = real.split("=", 1); sid, sig = value.rsplit(".", 1)
        forged = [f"{name}=", f"{name}=abc", f"{name}=abc.def", f"{name}={sid}.{'A' * len(sig)}", f"{name}={sid}x.{sig}", f"{name}=.{sig}", f"{name}={sid}",
                  f"hx_dash={value}" if name != "hx_dash" else f"other={value}"]
        for c in forged:
            self.assertEqual(self.get("/data.js", cookie=c)["statusCode"], 401, c)
        self.assertEqual(self.get("/data.js", headers={"accept-encoding": "gzip"}, cookie=real)["statusCode"], 200)

    def test_the_sign_in_screen_and_its_files_are_open(self):
        r = self.get("/login")
        self.assertEqual(r["statusCode"], 200)
        page = body(r).decode()
        self.assertIn("Helixona Dashboard", page); self.assertIn("Work email", page); self.assertNotIn("BILLING_DATA", page)
        self.assertIn("frame-ancestors 'none'", r["multiValueHeaders"]["Content-Security-Policy"][0])
        for path in ("/public/qrcode.js", "/public/fonts/playfair-display-latin-400-normal.woff2"):
            self.assertEqual(self.get(path)["statusCode"], 200, path)
        for path in ("/public/../index.html", "/public/%2e%2e/data.js", "/public//x", "/public/missing.png"):
            self.assertIn(self.get(path)["statusCode"], (400, 404), path)

    def test_which_version_is_live_can_be_read_without_signing_in(self):
        self.s3.put_object(Bucket=BUCKET, Key="site/public/version.json", Body=b'{"commit": "abc1234", "deployed": "2026-12-07T14:00:00Z"}\n')   # what deploy.sh writes
        r = self.get("/public/version.json")
        self.assertEqual((r["statusCode"], json.loads(body(r))["commit"]), (200, "abc1234"))
        self.assertEqual(r["multiValueHeaders"]["Cache-Control"], ["no-store"]); self.assertIn("application/json", r["multiValueHeaders"]["Content-Type"][0])

    def test_only_this_sites_own_page_can_ask_to_sign_in(self):
        good = {"email": "karina@example.com", "password": GOOD}
        self.assertEqual(self.post("/api/auth/password/signin", good, headers={"x-requested-with": ""})[0], 403)
        self.assertEqual(self.post("/api/auth/password/signin", good, headers={"origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.site.handler({"httpMethod": "POST", "path": "/api/auth/password/signin", "body": "not json", "headers": {"x-requested-with": "helixona"}})["statusCode"], 400)
        self.assertEqual(self.get("/", method="POST")["statusCode"], 405)
        self.assertEqual(self.get("/", method="DELETE")["statusCode"], 405)
        self.assertEqual(self.directory.calls, [])                 # none of these reached the directory


class SigningIn(Base):
    def test_password_then_authenticator_code(self):
        status, out, cookie = self.post("/api/auth/password/signin", {"email": " Karina@Example.com ", "password": GOOD})
        self.assertEqual((status, out["challenge"]), (200, "MFA")); self.assertIsNone(cookie)
        self.assertEqual(self.get("/data.js")["statusCode"], 401)                       # the password alone opens nothing
        status, out, cookie = self.post("/api/auth/password/challenge", {"email": "karina@example.com", "session": out["session"], "challenge": "MFA", "code": "000000"})
        self.assertEqual((status, out["error"]["code"]), (400, "invalid_code"))
        status, out = self.sign_in()
        self.assertEqual((status, out), (200, {"ok": True}))
        for flag in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/", "Max-Age=28800"): self.assertIn(flag, self.last_cookie())
        self.assertTrue(self.cookie.startswith("__Host-hx_dash="))
        r = self.get("/")
        self.assertEqual(r["statusCode"], 200); self.assertIn(b"Company overview", body(r))
        self.assertEqual(json.loads(body(self.get("/api/me"))), {"email": "karina@example.com", "name": "Karina Example"})
        self.assertEqual(self.get("/login", {"next": "%2Fupload"})["multiValueHeaders"]["Location"], ["/upload"])   # already in: straight on
        self.assertEqual(self.get("/login", {"next": "https%3A%2F%2Fevil.example"})["multiValueHeaders"]["Location"], ["/"])

    def last_cookie(self):
        _, _, cookie = self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": GOOD}); self.cookie_before = self.cookie
        status, out, cookie = self.post("/api/auth/password/challenge", {"email": "karina@example.com", "session": _session(self), "challenge": "MFA", "code": fake_directory.CODE})
        return cookie

    def test_wrong_password_and_unknown_account_get_the_same_answer(self):
        a = self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": "wrong"})
        b = self.post("/api/auth/password/signin", {"email": "nobody@example.com", "password": "wrong"})
        self.assertEqual(a[:2], b[:2]); self.assertEqual(a[0], 401); self.assertEqual(a[1]["error"]["message"], "Incorrect email or password.")
        self.directory.users["karina@example.com"]["enabled"] = False
        self.assertEqual(self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": GOOD})[:2], a[:2])
        for bad in ({}, {"email": "x"}, {"email": "a@b.co"}, {"email": "a@b.co", "password": ""}, {"email": "a@b.co", "password": "x" * 300}, {"email": ["a@b.co"], "password": "x"}):
            self.assertEqual(self.post("/api/auth/password/signin", bad)[0], 400, bad)

    def test_a_broken_registration_is_not_reported_as_a_wrong_password(self):
        self.auth._secret = "not-the-real-secret"
        status, out, _ = self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": GOOD})
        self.assertEqual((status, out["error"]["code"]), (502, "auth_unavailable"))

    def test_a_correct_account_outside_the_group_is_told_and_gets_no_session(self):
        status, out = self.sign_in("nurse@example.com")
        self.assertEqual((status, out["error"]["code"]), (403, "no_access")); self.assertIn("has not been given access", out["error"]["message"])
        self.assertIsNone(self.cookie); self.assertEqual(self.get("/data.js")["statusCode"], 401)
        self.assertEqual(self.ddb.scan(TableName="helixona-dashboard-sessions", FilterExpression="begins_with(id, :p)", ExpressionAttributeValues={":p": {"S": "s#"}})["Count"], 0)

    def test_first_time_temporary_password_then_authenticator_setup(self):
        status, out, _ = self.post("/api/auth/password/signin", {"email": "new@example.com", "password": "Temporary-123456!"})
        self.assertEqual(out["challenge"], "NEW_PASSWORD_REQUIRED")
        status, weak, _ = self.post("/api/auth/password/challenge", {"email": "new@example.com", "session": out["session"], "challenge": "NEW_PASSWORD_REQUIRED", "newPassword": "short"})
        self.assertEqual(weak["error"]["code"], "password_policy")
        status, out, _ = self.post("/api/auth/password/challenge", {"email": "new@example.com", "session": out["session"], "challenge": "NEW_PASSWORD_REQUIRED", "newPassword": "A-brand-new-Pass-77"})
        self.assertEqual(out["challenge"], "MFA_SETUP")
        self.assertEqual(out["secret"], "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP")
        self.assertEqual(out["otpauthUrl"], "otpauth://totp/Helixona%20Assistant:new%40example.com?secret=JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP&issuer=Helixona%20Assistant&algorithm=SHA1&digits=6&period=30")
        status, bad, _ = self.post("/api/auth/password/challenge", {"email": "new@example.com", "session": out["session"], "challenge": "MFA_SETUP", "code": "111111"})
        self.assertEqual(bad["error"]["code"], "invalid_code")
        status, done, cookie = self.post("/api/auth/password/challenge", {"email": "new@example.com", "session": out["session"], "challenge": "MFA_SETUP", "code": fake_directory.CODE})
        self.assertEqual((status, done), (200, {"ok": True})); self.assertIsNotNone(cookie)
        self.assertEqual(self.get("/api/auth/session")["statusCode"], 200)
        self.assertEqual(self.post("/api/auth/password/challenge", {"email": "new@example.com", "session": "a-session-that-is-no-longer-valid-0001", "challenge": "MFA", "code": "123456"})[1]["error"]["code"], "session_expired")

    def test_forgot_password(self):
        self.assertEqual(self.post("/api/auth/password/forgot", {"email": "nobody@example.com"})[:2], (200, {"ok": True}))       # says nothing about who exists
        self.assertEqual(self.post("/api/auth/password/forgot", {"email": "karina@example.com"})[:2], (200, {"ok": True}))
        self.assertEqual(self.post("/api/auth/password/reset", {"email": "karina@example.com", "code": "000000", "newPassword": "Another-Good-Pass-5"})[1]["error"]["code"], "invalid_code")
        self.assertEqual(self.post("/api/auth/password/reset", {"email": "karina@example.com", "code": "654321", "newPassword": "Another-Good-Pass-5"})[:2], (200, {"ok": True}))
        self.assertEqual(self.sign_in(password=GOOD)[0], 401)
        self.assertEqual(self.sign_in(password="Another-Good-Pass-5"), (200, {"ok": True}))

    def test_too_many_attempts_from_one_address_are_stopped(self):
        seen = [self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": "wrong"}, ip="198.51.100.200, 203.0.113.50")[0] for _ in range(32)]
        self.assertEqual(seen[:30], [401] * 30); self.assertEqual(seen[30:], [429, 429])
        self.assertEqual(self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": "wrong"}, ip="203.0.113.51")[0], 401)   # another address is not affected
        self.assertEqual(self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": "wrong"}, ip="6.6.6.6, 203.0.113.50")[0], 429)   # a forged first hop does not help
        self.clock[0] += 301
        self.assertEqual(self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": "wrong"}, ip="203.0.113.50")[0], 401)

    def test_nothing_secret_is_written_to_the_log_or_the_table(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.sign_in(); self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": "Wrong-But-Typed-1!"})
        log = out.getvalue(); value = self.cookie.split("=", 1)[1]; sid = value.rsplit(".", 1)[0]
        self.assertIn('"audit": "login"', log); self.assertIn('"audit": "login_failed"', log)
        for secret in (GOOD, "Wrong-But-Typed-1!", fake_directory.CODE, fake_directory.SECRET, sid, value):
            self.assertNotIn(secret, log)
        table = json.dumps(self.ddb.scan(TableName="helixona-dashboard-sessions")["Items"])
        for secret in (GOOD, fake_directory.SECRET, sid): self.assertNotIn(secret, table)


def _session(test):
    return test.post("/api/auth/password/signin", {"email": "karina@example.com", "password": GOOD})[1]["session"]


class Sessions(Base):
    def test_a_session_ends_after_inactivity_and_at_the_latest_after_eight_hours(self):
        self.sign_in()
        self.clock[0] += 899; self.assertEqual(self.get("/api/auth/session")["statusCode"], 200)      # activity keeps it open
        self.clock[0] += 899; self.assertEqual(self.get("/api/auth/session")["statusCode"], 200)
        self.clock[0] += 901; self.assertEqual(self.get("/api/auth/session")["statusCode"], 401)      # fifteen minutes of nothing closes it
        self.assertEqual(self.get("/data.js")["statusCode"], 401)
        self.cookie = None; self.sign_in(); start = self.clock[0]
        while self.clock[0] - start < 28800 - 600:
            self.clock[0] += 600; self.assertEqual(self.get("/api/auth/session")["statusCode"], 200)
        self.clock[0] = start + 28800; self.assertEqual(self.get("/api/auth/session")["statusCode"], 401)   # however active

    def test_signing_out_really_ends_it(self):
        self.sign_in(); old = self.cookie
        r = self.get("/logout")
        self.assertEqual((r["statusCode"], r["multiValueHeaders"]["Location"]), (302, ["/login"])); self.assertIn("Max-Age=0", r["multiValueHeaders"]["Set-Cookie"][0])
        self.assertEqual(self.get("/data.js", cookie=old)["statusCode"], 401)                           # the old cookie no longer works anywhere
        self.sign_in(); old = self.cookie
        self.assertEqual(self.post("/api/auth/logout", {})[0], 200)
        self.assertEqual(self.get("/data.js", cookie=old)["statusCode"], 401)

    def test_disabling_the_account_or_removing_it_from_the_group_closes_the_dashboard(self):
        for change in ("disable", "remove", "delete"):
            self.cookie = None; self.directory = fake_directory.Directory(); self.auth.IDP = self.auth.ADMIN = self.directory
            self.sign_in()
            u = self.directory.users["karina@example.com"]
            if change == "disable": u["enabled"] = False
            elif change == "remove": u["groups"] = ["staff"]
            else: del self.directory.users["karina@example.com"]
            self.clock[0] += 300; self.assertEqual(self.get("/api/auth/session")["statusCode"], 200, change)     # not asked yet
            self.clock[0] += 301; self.assertEqual(self.get("/api/auth/session")["statusCode"], 401, change)     # asked within ten minutes: closed
            self.assertEqual(self.get("/data.js")["statusCode"], 401, change)

    def test_if_the_directory_cannot_be_asked_the_session_is_closed_rather_than_trusted_for_long(self):
        self.sign_in(); self.directory.down = True
        for _ in range(3):
            self.clock[0] += 700; self.assertEqual(self.get("/api/auth/session")["statusCode"], 200)
        self.clock[0] += 700; self.assertEqual(self.get("/api/auth/session")["statusCode"], 401)

    def test_the_secret_is_read_once_and_requests_do_not_hammer_the_directory(self):
        self.sign_in(); self.directory.calls.clear()
        for _ in range(20): self.get("/data.js", headers={"accept-encoding": "gzip"})
        self.assertEqual(self.directory.calls, [])


class RememberedBrowser(Base):
    """After one full sign-in the dashboard remembers the browser and does not ask for the authenticator code again there.
    (The Assistant is a different application and always asks; nothing here touches it.)"""
    def setUp(self):
        os.environ["SESSION_TRUST_DAYS"] = "30"
        super().setUp()

    def tearDown(self):
        os.environ["SESSION_TRUST_DAYS"] = "0"; super().tearDown()

    def asked_to_sign_in(self):
        return [c for c in self.directory.calls if c in ("initiate_auth", "respond_to_auth_challenge")]

    def test_the_code_is_asked_once_and_not_again_on_that_browser(self):
        status, out, _ = self.post("/api/auth/password/signin", {"email": "karina@example.com", "password": GOOD})
        self.assertEqual(out["challenge"], "MFA"); self.assertIsNone(self.trust)              # the first time is a full sign-in
        r = self.site.handler({"httpMethod": "POST", "path": "/api/auth/password/challenge", "isBase64Encoded": False,
                               "body": json.dumps({"email": "karina@example.com", "session": out["session"], "challenge": "MFA", "code": fake_directory.CODE}),
                               "multiValueQueryStringParameters": {}, "multiValueHeaders": {"x-requested-with": ["helixona"], "x-forwarded-for": ["203.0.113.9"]}})
        cookies = r["multiValueHeaders"]["Set-Cookie"]; self.apply(r)
        self.assertEqual(len(cookies), 2)
        remembered = next(c for c in cookies if "hx_trust" in c)
        for flag in ("__Host-hx_trust=", "HttpOnly", "Secure", "SameSite=Lax", "Path=/", f"Max-Age={30 * 86400}"): self.assertIn(flag, remembered)
        # the working day ends: the session is gone, the browser is still remembered
        self.cookie = None; self.clock[0] += 3 * 86400; self.directory.calls.clear()
        r = self.get("/")
        self.assertEqual((r["statusCode"], r["multiValueHeaders"]["Location"]), (302, ["/"])); self.assertIsNotNone(self.cookie)
        r = self.get("/"); self.assertEqual(r["statusCode"], 200); self.assertIn(b"Company overview", body(r))
        self.assertEqual(json.loads(body(self.get("/api/me")))["email"], "karina@example.com")
        self.assertEqual(self.asked_to_sign_in(), [])                                        # no password, no code: nobody was asked anything
        self.cookie = None
        self.assertEqual(self.get("/upload")["multiValueHeaders"]["Location"], ["/upload"])   # any page works the same way

    def test_signing_out_forgets_the_browser(self):
        for how in ("link", "button"):
            self.sign_in(); old = self.trust; self.assertIsNotNone(old)
            if how == "link": self.assertEqual(len(self.get("/logout")["multiValueHeaders"]["Set-Cookie"]), 2)
            else: self.assertEqual(self.post("/api/auth/logout", {})[0], 200)
            self.assertIsNone(self.cookie); self.assertIsNone(self.trust)
            self.assertEqual(self.get("/")["multiValueHeaders"]["Location"], ["/login"], how)
            self.assertEqual(self.get("/", cookie=old)["multiValueHeaders"]["Location"], ["/login"], how)   # the old remembered cookie is dead too

    def test_a_session_that_runs_out_does_not_forget_the_browser(self):
        self.sign_in(); remembered = self.trust
        for why in ("idle", "expired"):                                     # what the open page does by itself after a quiet while
            r = self.get("/logout", query={"reason": why})
            self.assertEqual(r["multiValueHeaders"]["Location"], [f"/login?reason={why}"]); self.assertIsNone(self.cookie)
            self.assertEqual(self.trust.split(";")[0], remembered.split(";")[0])
            r = self.get("/login", query={"reason": why})                   # ...and the sign-in screen lets the browser straight back in
            self.assertEqual((r["statusCode"], r["multiValueHeaders"]["Location"]), (302, [f"/login?reason={why}"])); self.assertIsNotNone(self.cookie)
            self.assertEqual(self.get("/login", query={"reason": why})["multiValueHeaders"]["Location"], ["/"])
            self.assertEqual(self.get("/")["statusCode"], 200)

    def test_it_comes_back_to_the_page_that_was_asked_for_and_nowhere_else(self):
        self.sign_in()
        for path, query, dest in (("/upload", None, "/upload"), ("/index.html", None, "/"), ("/connections", {"done": "quickbooks"}, "/connections?done=quickbooks"),
                                  ("/connect/microsoft/callback", {"code": "0.AbC-_x%2Fy", "state": "s1"}, "/connect/microsoft/callback?code=0.AbC-_x%2Fy&state=s1"),
                                  ("//evil.example/x", None, "/"), ("/\\evil.example", None, "/"), ("/a/../b", None, "/"),
                                  ("/upload", {"next": "https://evil.example"}, "/upload"), ("/upload", {"a": "x\r\nSet-Cookie: y=1"}, "/upload")):
            self.cookie = None
            r = self.get(path, query=query)
            self.assertEqual((r["statusCode"], r["multiValueHeaders"]["Location"]), (302, [dest]), path)
        self.cookie = None
        self.assertEqual(self.post("/api/connections/disconnect", {"service": "quickbooks"})[0], 401)    # only looking is automatic; actions need the session

    def test_it_stops_working_when_access_is_taken_away(self):
        for change in ("disable", "remove", "delete"):
            self.cookie = self.trust = None; self.directory = fake_directory.Directory(); self.auth.IDP = self.auth.ADMIN = self.directory
            self.sign_in(); self.cookie = None; u = self.directory.users["karina@example.com"]
            if change == "disable": u["enabled"] = False
            elif change == "remove": u["groups"] = ["staff"]
            else: del self.directory.users["karina@example.com"]
            self.assertEqual(self.get("/")["multiValueHeaders"]["Location"], ["/login"], change)
            self.assertIsNone(self.cookie, change)
        self.assertEqual(self.ddb.scan(TableName="helixona-dashboard-sessions", FilterExpression="begins_with(id, :p)", ExpressionAttributeValues={":p": {"S": "tr#"}})["Count"], 1)   # only the deleted account's is left (it cannot be asked about)

    def test_it_cannot_be_forged_and_is_forgotten_after_thirty_days_without_use(self):
        self.sign_in(); real = self.trust.split(";")[0]; name, value = real.split("=", 1); tok, sig = value.rsplit(".", 1)
        for forged in (f"{name}=abc.def", f"{name}={tok}.{'A' * len(sig)}", f"{name}={tok}x.{sig}", f"{name}={tok}", f"{name}="):
            self.assertEqual(self.get("/", cookie=forged)["multiValueHeaders"]["Location"], ["/login"], forged)
        for _ in range(3):                                                  # used every few weeks: each use renews it
            self.cookie = None; self.clock[0] += 29 * 86400
            r = self.get("/"); self.assertEqual(r["multiValueHeaders"]["Location"], ["/"])
            self.assertTrue(any("hx_trust" in c and f"Max-Age={30 * 86400}" in c for c in r["multiValueHeaders"]["Set-Cookie"]))
        self.cookie = None; self.clock[0] += 31 * 86400                     # then not opened for a month
        self.assertEqual(self.get("/")["multiValueHeaders"]["Location"], ["/login"])
        self.assertEqual(self.ddb.scan(TableName="helixona-dashboard-sessions", FilterExpression="begins_with(id, :p)", ExpressionAttributeValues={":p": {"S": "tr#"}})["Count"], 0)

    def test_an_account_without_access_is_never_remembered(self):
        status, out = self.sign_in("nurse@example.com")
        self.assertEqual(status, 403); self.assertIsNone(self.trust); self.assertIsNone(self.cookie)

    def test_the_remembered_value_is_not_kept_in_the_table_or_the_log(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.sign_in(); self.cookie = None; self.get("/")
        tok = self.trust.split("=", 1)[1].rsplit(".", 1)[0]
        self.assertIn('"audit": "login_remembered"', out.getvalue())
        self.assertNotIn(tok, out.getvalue()); self.assertNotIn(tok, json.dumps(self.ddb.scan(TableName="helixona-dashboard-sessions")["Items"]))


class SiteTests(Base):
    def setUp(self):
        super().setUp(); self.sign_in()

    def test_pages_and_files(self):
        r = self.get("/")
        self.assertEqual(r["statusCode"], 200)
        self.assertIn(b"Company overview", body(r))
        h = r["multiValueHeaders"]
        self.assertTrue(h["Content-Type"][0].startswith("text/html"))
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"][0])
        self.assertEqual(h["Cache-Control"], ["no-store"])
        r = self.get("/data.js", headers={"accept-encoding": "gzip, br"})
        self.assertEqual(r["statusCode"], 200)
        self.assertEqual(r["multiValueHeaders"]["Content-Encoding"], ["gzip"])
        self.assertLess(len(r["body"]), 1_000_000, "a Lambda behind a load balancer may answer with at most 1 MB")
        with open(os.path.join(REPO, "data.js"), "rb") as f: self.assertEqual(body(r, gz=True), f.read())
        self.assertIn(b"Drop the reports here", body(self.get("/upload")))
        self.assertEqual(body(self.get("/", method="HEAD")), b"")

    def test_large_file_is_handed_out_as_a_short_private_link(self):
        self.s3.put_object(Bucket=BUCKET, Key="private/big.xlsx", Body=os.urandom(1_200_000))
        r = self.get("/private/big.xlsx")
        self.assertEqual(r["statusCode"], 302)
        self.assertIn("X-Amz-Expires=60", r["multiValueHeaders"]["Location"][0])

    def test_even_signed_in_only_the_intended_folders_are_served(self):
        self.s3.put_object(Bucket=BUCKET, Key="inbox/secret.xlsx", Body=b"x")
        self.s3.put_object(Bucket=BUCKET, Key="current/claims.xlsx", Body=b"x")
        for path in ("/inbox/secret.xlsx", "/current/claims.xlsx", "/archive/claims/a.xlsx", "/status.json", "/site/index.html", "/locks/pipeline", "/pending/x.pdf"):
            self.assertEqual(self.get(path)["statusCode"], 404, path)
        for path in ("/../inbox/secret.xlsx", "/%2e%2e/inbox/secret.xlsx", "/private/../inbox/secret.xlsx", "//inbox/secret.xlsx"):
            self.assertIn(self.get(path)["statusCode"], (400, 404), path)
        self.assertEqual(self.get("/does-not-exist.js")["statusCode"], 404)

    def test_upload_form(self):
        r = self.get("/api/upload-url", {"name": "361.05%20Financial%20Analysis.xlsx"})
        self.assertEqual(r["statusCode"], 200)
        form = json.loads(body(r))
        self.assertRegex(form["key"], r"^inbox/\d{8}T\d{6}_361\.05 Financial Analysis\.xlsx$")
        self.assertEqual(form["fields"]["x-amz-meta-uploaded-by"], "karina@example.com")       # taken from the session, not from the request
        self.assertEqual(form["url"], f"https://{BUCKET}.s3.us-west-2.amazonaws.com/")
        policy = json.loads(base64.b64decode(form["fields"]["policy"]))
        self.assertIn(["content-length-range", 1, 60 * 1024 * 1024], policy["conditions"])
        self.assertIn({"key": form["key"]}, policy["conditions"])
        for bad in ("virus.exe", "page.html", "", "..%2F..%2Fsite%2Findex.html"):
            self.assertEqual(self.get("/api/upload-url", {"name": bad})["statusCode"], 400, bad)
        # a name that tries to climb out of the inbox is flattened, never obeyed
        key = json.loads(body(self.get("/api/upload-url", {"name": "..%2F..%2Fsite%2Fdata.xlsx"})))["key"]
        self.assertRegex(key, r"^inbox/\d{8}T\d{6}_data\.xlsx$")

    def test_the_finance_tab_is_for_its_own_group(self):
        self.assertFalse(json.loads(body(self.get("/api/auth/session")))["finance"])
        self.assertIn(b"FINANCE_HIDDEN", raw(self.get("/finance.js")))                       # the QuickBooks figures are not sent at all
        self.cookie = None; self.directory.users["karina@example.com"]["groups"].append("finance"); self.sign_in()
        self.assertTrue(json.loads(body(self.get("/api/auth/session")))["finance"])
        self.assertNotIn(b"FINANCE_HIDDEN", raw(self.get("/finance.js")))

    def test_the_claims_group_sees_only_the_claims_page(self):
        self.auth.CLAIMS_GROUPS = {"claims"}
        self.assertFalse(json.loads(body(self.get("/api/auth/session")))["claimsOnly"])                     # a member of the whole dashboard keeps it
        self.assertEqual(self.get("/")["statusCode"], 200)
        self.cookie = None; self.directory.users["karina@example.com"]["groups"] = ["claims"]; self.sign_in()
        self.assertTrue(json.loads(body(self.get("/api/auth/session")))["claimsOnly"])
        self.assertEqual(self.get("/claims")["statusCode"], 200)
        r = self.get("/"); self.assertEqual((r["statusCode"], r["multiValueHeaders"]["Location"]), (302, ["/claims"]))
        self.assertEqual(self.get("/upload")["statusCode"], 302)
        for p in ("/api/upload-url", "/api/connections", "/private/checks_to_enter.csv", "/reports/weekly_2026-11-23.html", "/upload.js"):
            self.assertEqual(self.get(p)["statusCode"], 403, p)
        self.assertIn(b"FINANCE_HIDDEN", raw(self.get("/finance.js"))); self.assertEqual(raw(self.get("/inquiries.js")), b"window.INQUIRIES_DATA = null;")
        self.s3.put_object(Bucket=BUCKET, Key="private/raw/eCW_361.05_claims.csv", Body=b"Claim No\r\n1\r\n"); self.s3.put_object(Bucket=BUCKET, Key="private/raw/eCW_31.01_aging.csv", Body=b"x")
        self.assertEqual(self.get("/private/raw/eCW_361.05_claims.csv")["statusCode"], 200)       # the claim report as eCW gave it
        self.assertEqual(self.get("/private/raw/eCW_31.01_aging.csv")["statusCode"], 403)
        self.assertIn(self.get("/data.js")["statusCode"], (200, 302))            # the figures the page reads (a large file is handed over by a short-lived link)

    def test_status_and_plain_events(self):
        self.assertIsNone(json.loads(body(self.get("/api/status")))["refreshedAt"])
        session = json.loads(body(self.get("/api/auth/session")))
        self.assertEqual((session["email"], session["idleTimeoutSeconds"]), ("karina@example.com", 900))
        # a plain (single-value) event is answered in the same shape
        r = self.site.handler({"httpMethod": "GET", "path": "/api/me", "headers": {}})
        self.assertIn("headers", r); self.assertNotIn("multiValueHeaders", r); self.assertEqual(r["statusCode"], 401)


class Connections(Base):
    """Connecting QuickBooks and Microsoft 365 from the dashboard, with both services played by stand-ins."""
    def setUp(self):
        super().setUp(); self.sign_in()
        self.secret("quickbooks", {"clientId": "qb-id", "clientSecret": "qb-secret"})
        self.secret("microsoft", {"clientId": "ms-id", "clientSecret": "ms-secret", "tenantId": "tenant-1"})

    def fake_web(self, method, url, headers=None, form=None, timeout=20):
        self.web.append((method, url, headers or {}, form))
        if url == "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer":
            assert headers["Authorization"] == "Basic " + base64.b64encode(b"qb-id:qb-secret").decode() and "client_secret" not in form
            if form.get("code") == "good-code" and form["redirect_uri"] == "https://dashboard.example.com/connect/quickbooks/callback":
                return 200, {}, json.dumps({"access_token": "a1", "refresh_token": "qb-refresh-1", "expires_in": 3600}).encode()
            return 400, {}, json.dumps({"error": "invalid_grant"}).encode()
        if url == "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/token":
            assert form["client_id"] == "ms-id" and form["client_secret"] == "ms-secret" and "Authorization" not in headers
            return 200, {}, json.dumps({"access_token": "m1", "refresh_token": "ms-refresh-1"}).encode()
        raise AssertionError(f"unexpected request to {url}")

    def start(self, service):
        r = self.get(f"/connect/{service}"); self.assertEqual(r["statusCode"], 302)
        where = r["multiValueHeaders"]["Location"][0]; q = dict(p.split("=", 1) for p in where.split("?", 1)[1].split("&"))
        return where, q

    def test_connect_quickbooks_round_trip(self):
        where, q = self.start("quickbooks")
        self.assertTrue(where.startswith("https://appcenter.intuit.com/connect/oauth2?"))
        self.assertEqual((q["client_id"], q["response_type"], q["scope"]), ("qb-id", "code", "com.intuit.quickbooks.accounting"))
        self.assertEqual(q["redirect_uri"], "https%3A%2F%2Fdashboard.example.com%2Fconnect%2Fquickbooks%2Fcallback")
        self.assertNotIn("qb-secret", where)
        back = self.get("/connect/quickbooks/callback", {"code": "good-code", "state": q["state"], "realmId": "9130350000000000"})
        self.assertEqual(back["multiValueHeaders"]["Location"], ["/connections?ok=quickbooks"])
        saved = self.secret("quickbooks")
        self.assertEqual((saved["refreshToken"], saved["realmId"], saved["connectedBy"]), ("qb-refresh-1", "9130350000000000", "karina@example.com"))
        st = json.loads(body(self.get("/api/connections")))["quickbooks"]
        self.assertEqual((st["registered"], st["connected"], st["by"]), (True, True, "karina@example.com"))
        for secret in ("qb-secret", "qb-refresh-1", "qb-id"): self.assertNotIn(secret, body(self.get("/api/connections")).decode())      # the page never sees them
        again = self.get("/connect/quickbooks/callback", {"code": "good-code", "state": q["state"], "realmId": "9130350000000000"})
        self.assertIn("problem=", again["multiValueHeaders"]["Location"][0])                    # the same return trip cannot be replayed

    def test_a_return_trip_is_only_accepted_from_the_session_that_started_it(self):
        _, q = self.start("quickbooks"); mine = self.cookie
        self.cookie = None; self.directory.users["nurse@example.com"]["groups"].append("dashboard"); self.sign_in("nurse@example.com")
        r = self.get("/connect/quickbooks/callback", {"code": "good-code", "state": q["state"], "realmId": "9130350000000000"})
        self.assertIn("problem=", r["multiValueHeaders"]["Location"][0]); self.assertNotIn("refreshToken", self.secret("quickbooks"))
        self.cookie = mine
        for bad in ({"code": "good-code", "state": "made-up", "realmId": "9130350000000000"}, {"error": "access_denied", "state": "x"}):
            self.assertIn("problem=", self.get("/connect/quickbooks/callback", bad)["multiValueHeaders"]["Location"][0])
        _, q = self.start("quickbooks")
        r = self.get("/connect/quickbooks/callback", {"code": "wrong-code", "state": q["state"], "realmId": "9130350000000000"})
        self.assertIn("did+not+accept", r["multiValueHeaders"]["Location"][0]); self.assertNotIn("refreshToken", self.secret("quickbooks"))
        self.cookie = None
        self.assertEqual(self.get("/connect/quickbooks")["statusCode"], 401); self.assertEqual(self.get("/api/connections")["statusCode"], 401)
        self.assertEqual(self.get("/connections")["multiValueHeaders"]["Location"], ["/login?next=%2Fconnections"])

    def test_microsoft_link_connect_and_disconnect(self):
        self.assertEqual(self.post("/api/connections/tracker-link", {"url": "https://evil.example/x.xlsx"})[0], 400)
        link = "https://helixona-my.sharepoint.com/:x:/r/personal/marie_helixona_com/Documents/MF%20Patient%20Tracker.xlsx?d=w1&e=abc"
        self.assertEqual(self.post("/api/connections/tracker-link", {"url": link})[:2], (200, {"ok": True}))
        where, q = self.start("microsoft")
        self.assertTrue(where.startswith("https://login.microsoftonline.com/tenant-1/oauth2/v2.0/authorize?")); self.assertEqual(q["scope"], "offline_access+Files.Read.All+Mail.Read")
        self.get("/connect/microsoft/callback", {"code": "c", "state": q["state"]})
        saved = self.secret("microsoft"); self.assertEqual((saved["refreshToken"], saved["fileUrl"]), ("ms-refresh-1", link))
        self.assertEqual(self.post("/api/connections/disconnect", {"service": "microsoft"})[0], 200)
        saved = self.secret("microsoft"); self.assertNotIn("refreshToken", saved); self.assertEqual((saved["clientId"], saved["fileUrl"]), ("ms-id", link))
        self.assertEqual(self.post("/api/connections/disconnect", {"service": "other"})[0], 400)
        self.assertEqual(self.post("/api/connections/pull", {}, headers={"x-requested-with": ""})[0], 403)

    def test_an_unregistered_service_explains_itself(self):
        self.secret("quickbooks", {})
        r = self.get("/connect/quickbooks")
        self.assertIn("has+not+been+registered", r["multiValueHeaders"]["Location"][0]); self.assertEqual(self.web, [])
        self.assertFalse(json.loads(body(self.get("/api/connections")))["quickbooks"]["registered"])

    def test_saving_before_the_setup_was_run_says_what_is_missing(self):
        boto3.client("secretsmanager", region_name="us-west-2").delete_secret(SecretId="helixona-dashboard/connect-microsoft", ForceDeleteWithoutRecovery=True)
        status, out, _ = self.post("/api/connections/tracker-link", {"url": "https://x-my.sharepoint.com/:x:/r/personal/a/Documents/T.xlsx"})
        self.assertEqual(status, 400); self.assertIn("connect_setup.sh", out["error"]["message"])

    def test_read_them_now_starts_the_refresh_job(self):
        calls = []; self.site.LAMBDA = type("L", (), {"invoke": lambda self_, **kw: calls.append(kw)})()
        self.assertEqual(self.post("/api/connections/pull", {})[:2], (200, {"ok": True}))
        self.assertEqual((calls[0]["FunctionName"], calls[0]["InvocationType"], json.loads(calls[0]["Payload"])), ("helixona-dashboard-pipeline", "Event", {"mode": "refresh"}))


class ConnectedRefresh(Base):
    """The morning run reads QuickBooks and the tracker in SharePoint when they are connected."""
    def setUp(self):
        super().setUp()
        self.reports = fixtures.quickbooks_reports(); self.tracker_truth = fixtures.tracker(os.path.join(self.files, "t.xlsx"))
        self.qb_ok = True; self.graph_ok = {"shares"}; self.mail = []        # [(subject, attachment name, bytes)] in the connected inbox
        self.deposits = None; self.cleared = []

    def fake_web(self, method, url, headers=None, form=None, timeout=20):
        self.web.append((method, url, headers or {}, form)); h = headers or {}
        if url.startswith("https://oauth.platform.intuit.com/"):
            if not self.qb_ok or form.get("refresh_token") != self.secret("quickbooks")["refreshToken"]: return 400, {}, b'{"error":"invalid_grant"}'
            return 200, {}, json.dumps({"access_token": "qb-access", "refresh_token": "qb-refresh-2"}).encode()
        if url.startswith("https://quickbooks.api.intuit.com/v3/company/9130350000000000/query?") and self.deposits is not None:
            assert h["Authorization"] == "Bearer qb-access" and "FROM+Deposit" in url
            return 200, {}, json.dumps({"QueryResponse": {"Deposit": self.deposits}}).encode()
        if url.startswith("https://quickbooks.api.intuit.com/v3/company/9130350000000000/reports/TransactionList") and self.deposits is not None:
            assert "transaction_type=Deposit" in url
            rows = [{"ColData": [{"value": d["TxnDate"]}, {"value": "Deposit", "id": d["Id"]}, {"value": c}, {"value": str(d["TotalAmt"])}], "type": "Data"} for d, c in zip(self.deposits, self.cleared)]
            return 200, {}, json.dumps({"Columns": {"Column": [{"ColTitle": t, "MetaData": [{"Name": "ColKey", "Value": k}]} for t, k in (("Date", "tx_date"), ("Type", "txn_type"), ("Clr", "is_cleared"), ("Amount", "subt_nat_amount"))]},
                                        "Rows": {"Row": [{"Rows": {"Row": rows}}]}}).encode()
        if url.startswith("https://quickbooks.api.intuit.com/v3/company/9130350000000000/reports/"):
            assert h["Authorization"] == "Bearer qb-access" and "minorversion=" in url
            name = url.split("/reports/")[1].split("?")[0]
            if name == "ProfitAndLoss": assert "accounting_method=Cash" in url and "summarize_column_by=Month" in url
            return 200, {}, json.dumps(self.reports[name]).encode()
        if url.startswith("https://login.microsoftonline.com/tenant-1/"):
            return 200, {}, json.dumps({"access_token": "ms-access", "refresh_token": form["refresh_token"]}).encode()
        if url.startswith("https://graph.microsoft.com/v1.0/"):
            assert h["Authorization"] == "Bearer ms-access"
            if "/me/messages?" in url:
                assert "hasAttachments" in urllib.parse.unquote(url)
                return 200, {}, json.dumps({"value": [{"id": f"m{i}=", "subject": x[0], "receivedDateTime": "2026-12-27T19:18:00Z"} for i, x in enumerate(self.mail)]}).encode()
            if "/me/messages/" in url:
                x = self.mail[int(urllib.parse.unquote(url).split("/me/messages/m")[1].split("=")[0])]
                return 200, {}, json.dumps({"value": [{"name": x[1], "contentBytes": base64.b64encode(x[2]).decode()}]}).encode()
            kind = "shares" if "/shares/" in url else "sites" if "/sites/" in url else "me"
            return (302, {"Location": "https://download.example/one-time"}, b"") if kind in self.graph_ok else (403, {}, b'{"error":{"code":"accessDenied"}}')
        if url == "https://download.example/one-time":
            assert "Authorization" not in h                      # the key is never sent to the download address
            with open(os.path.join(self.files, "t.xlsx"), "rb") as f: return 200, {}, f.read()
        raise AssertionError(f"unexpected request to {url}")

    def connect(self):
        self.secret("quickbooks", {"clientId": "qb-id", "clientSecret": "qb-secret", "refreshToken": "qb-refresh-1", "realmId": "9130350000000000"})
        self.secret("microsoft", {"clientId": "ms-id", "clientSecret": "ms-secret", "tenantId": "tenant-1", "refreshToken": "ms-refresh-1",
                                  "fileUrl": "https://helixona-my.sharepoint.com/:x:/r/personal/marie_helixona_com/Documents/MF%20Patient%20Tracker.xlsx?d=w1&e=abc"})

    BANK_MAIL = ('"All Transactions (Helixona, Inc)"\nReport Date(s),2026-12-27 - 2027-01-02\nAccounts,000000\n'
                 'Date,ABA Routing #,Currency,Account Number,Account Name,BAI Type,BAI Code,CR Amount,DB Amount,Serial Num,Ref Num,Description\n'
                 '12/28/2026,1,USD,000000,Operating,Miscellaneous ACH Credit,169,"$1,234.50",$0.00,,1,CIGNA 1 HELIXONA HCCLAIMPMT\n'
                 '12/29/2026,1,USD,000000,Operating,Debit (Any Type),409,$0.00,$50.00,,2,Transfer\nREPORT TOTALS,,,,,,,"$1,234.50",$50.00,,,,\n').encode()

    def test_the_bank_report_is_picked_up_from_the_inbox_and_the_weekly_email_waits_for_it(self):
        self.connect(); boto3.client("ses", region_name="us-west-2").verify_email_identity(EmailAddress="reports@example.com")
        self.mail = [("Lunch on Friday", "menu.csv", b"a,b\n1,2\n"), ("Re: something else", "AllTransactions.csv", self.BANK_MAIL)]       # other mail is not opened or kept
        out = self.pipe.handler({"mode": "weekly", "week": "2026-12-28"})
        self.assertNotIn("bank", out["refresh"]["changed"])
        self.assertEqual(out["weekly"]["sent"], False); self.assertIn("waiting for the bank", out["weekly"]["reason"])
        self.assertEqual([u for _, u, _, _ in self.web if "/attachments" in u], [])
        self.mail.append(("Weekly FMB Deposit Report", "AllTransactions(Helixona,Inc)_20261228.csv", self.BANK_MAIL))
        out = self.pipe.handler({"mode": "weekly", "week": "2026-12-28"})
        self.assertIn("bank", out["refresh"]["changed"]); self.assertEqual(out["refresh"]["messages"], [])
        B = js(self.read("site/data.js").decode(), "window.BILLING_DATA")["bank"]
        self.assertEqual((B["reportThrough"], B["lastDate"]), ("2027-01-02", "2026-12-28"))
        self.assertEqual([c["amount"] for c in B["cells"] if c["date"] == "2026-12-28"], [1234.5])
        self.assertTrue(B["ecwByFamily"]); self.assertNotIn("000000", json.dumps(B))
        self.assertTrue(out["weekly"]["sent"])
        again = self.pipe.handler({"mode": "refresh"})["refresh"]          # the same report read again changes nothing
        self.assertNotIn("bank", again["changed"])

    def test_a_bank_report_dropped_on_the_upload_page_is_read(self):
        f = os.path.join(self.files, "AllTransactions.csv")
        with open(f, "wb") as o: o.write(self.BANK_MAIL)
        self.drop(f, "AllTransactions.csv")
        out = self.pipe.handler({"mode": "refresh"})["refresh"]
        self.assertIn("bank", out["changed"]); self.assertEqual(out["messages"], [])
        B = js(self.read("site/data.js").decode(), "window.BILLING_DATA")["bank"]
        self.assertEqual((B["reportThrough"], [c["amount"] for c in B["cells"] if c["date"] == "2026-12-28"]), ("2027-01-02", [1234.5]))
        self.assertEqual(len(self.keys("archive/bank_report/")), 1); self.assertEqual(self.keys("inbox/"), [])

    def test_the_monday_run_sends_the_weekly_email_without_the_bank_report(self):
        self.connect(); boto3.client("ses", region_name="us-west-2").verify_email_identity(EmailAddress="reports@example.com")
        self.assertFalse(self.pipe.handler({"mode": "weekly", "week": "2026-12-28"})["weekly"]["sent"])
        self.assertTrue(self.pipe.handler({"mode": "weekly", "week": "2026-12-28", "last": True})["weekly"]["sent"])

    def test_quickbooks_deposits_become_totals_by_kind_and_insurer(self):
        self.connect()
        line = lambda amount, name=None, kind="Customer", desc="": {"Amount": amount, "Description": desc, "DetailType": "DepositLineDetail",
                                                                  "DepositLineDetail": {"Entity": {"name": name, "type": kind, "value": "7"}} if name else {}}
        self.deposits = [{"Id": "1", "TxnDate": "2026-10-05", "TotalAmt": 1000.0, "PrivateNote": "vDeposit #", "Line": [line(1000.0)]},
                         {"Id": "2", "TxnDate": "2026-10-06", "TotalAmt": 500.0, "Line": [line(500.0, "Anthem Blue Cross Zeta Patient")]},
                         {"Id": "5", "TxnDate": "2026-10-07", "TotalAmt": 250.0, "Line": [line(250.0, "Cigna Health")]},
                         {"Id": "3", "TxnDate": "2026-11-03", "TotalAmt": 2000.0, "PrivateNote": "WEBBANK loan proceeds", "Line": [line(2000.0)]},
                         {"Id": "4", "TxnDate": "2026-11-03", "TotalAmt": 2000.0, "PrivateNote": "WEBBANK loan proceeds", "Line": [line(2000.0)]}]
        self.cleared = ["R", "C", "C", "R", ""]
        out = self.pipe.handler({"mode": "refresh"})["refresh"]
        self.assertEqual(out["messages"], [])
        raw = self.read("site/finance.js").decode(); F = js(raw, "window.FINANCE_DATA"); D = F["deposits"]
        self.assertEqual((D["months"], D["total"], D["enteredTwice"], D["count"]), (["2026-10", "2026-11"], [1750.0, 2000.0], [0.0, 2000.0], [3, 1]))
        self.assertEqual(F["incomeByPayer"]["rows"], {"Anthem Blue Cross / Blue Cross CA": [500.0, 0.0], "Cigna": [250.0, 0.0]}); self.assertEqual(F["incomeByPayer"]["unassigned"], [1000.0, 0.0])
        self.assertEqual({k["name"]: k["income"] for k in D["kinds"]}["Loan received"], False)
        self.assertEqual((D["lastMonthReconciled"], D["lastDeposit"]), ("2026-11", "2026-11-03"))
        self.assertEqual(len(F["plIncome"]), 2); self.assertTrue(F["notes"])
        self.assertNotIn("Zeta", raw); self.assertNotIn("vDeposit", raw)             # no customer name or deposit wording leaves the reading

    def test_nothing_is_fetched_when_nothing_is_connected(self):
        out = self.pipe.handler({"mode": "refresh"})["refresh"]
        self.assertEqual((out["changed"], out["messages"], self.web), ([], [], []))

    def test_quickbooks_reports_and_the_tracker_arrive_by_themselves(self):
        self.connect()
        out = self.pipe.handler({"mode": "refresh"})["refresh"]
        self.assertEqual((sorted(out["changed"]), out["messages"]), (["quickbooks", "tracker"], []))
        raw = self.read("site/finance.js").decode(); F = js(raw, "window.FINANCE_DATA"); t = self.reports["truth"]
        self.assertEqual((F["months"], F["basis"]), (t["months"], "Cash"))
        self.assertEqual(next(l["values"] for l in F["lines"] if l["name"] == "Net Income"), t["net"])
        self.assertEqual(next(l["values"] for l in F["balanceSheet"]["lines"] if l["name"] == "TOTAL ASSETS"), t["bank"]); self.assertEqual(F["balanceSheet"]["stock"], 1)
        self.assertEqual((F["arAging"]["total"], F["arAging"]["customersWithBalance"]), (t["ar_total"], 3))
        self.assertNotIn("Private Customer", raw)                                           # customer names stay in QuickBooks
        self.assertEqual(self.keys("current/quickbooks/"), ["current/quickbooks/quickbooks_BalanceSheet.json", "current/quickbooks/quickbooks_ProfitAndLoss.json"])
        self.assertEqual(self.secret("quickbooks")["refreshToken"], "qb-refresh-2")           # the renewed permission replaced the old one
        Q = js(self.read("site/inquiries.js"), "window.INQUIRIES_DATA"); self.assertEqual(Q["inquiries"], self.tracker_truth["n"])
        st = json.loads(self.read("status.json"))
        self.assertEqual((st["sources"]["quickbooks"]["by"], st["sources"]["tracker"]["file"]), ("connection", "tracker in SharePoint"))
        self.assertIsNotNone(st["dataThrough"]["quickbooks"])
        out = self.pipe.handler({"mode": "refresh"})["refresh"]                             # the next morning it works again with the renewed one
        self.assertEqual(out["messages"], [])

    def test_an_upload_does_not_reach_out_to_the_services(self):
        self.connect(); fixtures.denials(os.path.join(self.files, "d.xlsx")); self.drop(os.path.join(self.files, "d.xlsx"), "denials.xlsx")
        self.pipe.handler(self.upload_event()); self.assertEqual(self.web, [])

    def test_a_revoked_permission_is_reported_and_nothing_else_breaks(self):
        self.connect(); self.qb_ok = False; self.graph_ok = set(); before = self.read("site/finance.js")
        out = self.pipe.handler({"mode": "refresh"})["refresh"]
        self.assertEqual(out["changed"], []); text = " | ".join(out["messages"])
        self.assertIn("QuickBooks: QuickBooks did not accept the sign-in (invalid_grant)", text); self.assertIn("Admissions tracker: Microsoft 365 did not hand over the tracker (403)", text)
        self.assertEqual(self.read("site/finance.js"), before)
        import connections
        st = connections.status(); self.assertIn("invalid_grant", st["quickbooks"]["problem"]); self.assertIn("403", st["microsoft"]["problem"])
        for secret in ("qb-secret", "qb-refresh-1", "ms-refresh-1", "ms-access"): self.assertNotIn(secret, text + json.dumps(st))

    def test_the_tracker_is_found_by_its_place_in_onedrive_when_the_sharing_link_is_refused(self):
        self.connect(); self.secret("quickbooks", {}); self.graph_ok = {"sites"}
        out = self.pipe.handler({"mode": "refresh"})["refresh"]
        self.assertEqual((out["changed"], out["messages"]), (["tracker"], []))
        tried = [u for _, u, _, _ in self.web if u.startswith("https://graph.microsoft.com/")]
        self.assertIn("https://graph.microsoft.com/v1.0/sites/helixona-my.sharepoint.com:/personal/marie_helixona_com:/drive/root:/MF%20Patient%20Tracker.xlsx:/content", tried)


class PipelineTests(Base):
    def test_claim_report_refreshes_the_dashboard(self):
        before = js(self.read("site/data.js"), "window.BILLING_DATA")
        truth = fixtures.claims(os.path.join(self.files, "c.xlsx"))
        self.drop(os.path.join(self.files, "c.xlsx"), "any name at all.xlsx", by="karina@example.com")
        out = self.pipe.handler(self.upload_event())
        self.assertEqual(out["refresh"]["messages"], [])
        D = js(self.read("site/data.js"), "window.BILLING_DATA")
        m = D["measures"]; nk = len(D["keys"]); total = lambda name: round(sum(c[nk + m.index(name)] for c in D["cells"]), 2)
        self.assertGreater(truth["rows"], truth["claims"])                      # the export has more rows than claims...
        self.assertEqual(D["claimCount"], truth["claims"])                      # ...and a claim is counted once
        self.assertEqual(total("claims"), truth["claims"])
        self.assertEqual(total("billed"), truth["billed"])
        self.assertEqual(total("payments"), round(truth["payments"], 2))
        self.assertEqual(D["asOf"], "2026-11-27")
        self.assertEqual(D["bank"]["lastDate"], before["bank"]["lastDate"])     # sections fed by other sources are kept
        self.assertEqual(D["aging"]["asOf"], before["aging"]["asOf"])
        self.assertEqual(self.keys("inbox/"), [])
        self.assertEqual(len(self.keys("archive/claims/")), 1)
        self.assertIn("current/claims.xlsx", self.keys("current/"))
        self.assertIn("private/worklist.xlsx", self.keys("private/"))
        st = json.loads(self.read("status.json"))
        self.assertEqual(st["sources"]["claims"]["by"], "karina@example.com")
        self.assertEqual(st["sources"]["claims"]["file"], "any name at all.xlsx")
        self.assertEqual(st["dataThrough"]["claims"], "2026-11-27")
        self.assertTrue(st["worklist"])
        self.assertEqual(self.keys("locks/"), [])

    def test_the_other_three_reports(self):
        fixtures.visits(os.path.join(self.files, "v.xlsx")); fixtures.aging(os.path.join(self.files, "a.xlsx")); fixtures.denials(os.path.join(self.files, "d.xlsx"))
        before = js(self.read("site/data.js"), "window.BILLING_DATA")
        for f in "vad": self.drop(os.path.join(self.files, f + ".xlsx"), f"export-{f}.xlsx")
        out = self.pipe.handler(self.upload_event())["refresh"]
        self.assertEqual(out["messages"], [])
        self.assertEqual(set(out["changed"]), {"data", "aging", "visits", "denials"})
        D = js(self.read("site/data.js"), "window.BILLING_DATA")
        self.assertEqual(D["visits"]["total"][0], 200)
        self.assertEqual(D["denials"]["total"][1], 60)
        self.assertEqual(D["claimCount"], before["claimCount"])                 # claim figures untouched
        self.assertEqual(D["cells"], before["cells"])
        self.assertEqual(D["visits"]["asOf"], json.loads(self.read("status.json"))["sources"]["visits"]["received"][:10])
        self.assertNotIn("private/worklist.xlsx", self.keys("private/"))       # no claim report on file yet, so no worklist

    def test_the_visit_counts_by_appointment_date(self):
        fixtures.visits(os.path.join(self.files, "v.xlsx")); want = fixtures.visits_daily(os.path.join(self.files, "vd.xlsx"))
        self.drop(os.path.join(self.files, "v.xlsx"), "13.07.xlsx"); self.drop(os.path.join(self.files, "vd.xlsx"), "13.07 by date.xlsx")
        out = self.pipe.handler(self.upload_event())["refresh"]
        self.assertEqual(out["messages"], [])
        self.assertEqual(set(out["changed"]), {"data", "visits", "visits_daily"})
        daily = js(self.read("site/data.js"), "window.BILLING_DATA")["visits"]["daily"]
        self.assertEqual((daily["from"], daily["to"], len(daily["days"])), (want["from"], want["to"], 10))
        self.assertEqual(sum(v[0] for d in daily["days"].values() for v in d.values()), want["attended"])
        self.assertEqual(sum(v[1] for d in daily["days"].values() for v in d.values()), want["locked"])
        self.assertEqual(daily["patients"]["all"]["a"], 5)      # six a day, one of them cancelled
        self.assertNotIn(b"Sample, Person", self.read("site/data.js"))

    def test_a_file_that_is_not_a_report_changes_nothing(self):
        fixtures.not_a_report(os.path.join(self.files, "n.xlsx")); fixtures.broken_claims(os.path.join(self.files, "b.xlsx"))
        with open(os.path.join(self.files, "s.pdf"), "wb") as f: f.write(b"%PDF-1.4 statement")
        before = self.read("site/data.js")
        self.drop(os.path.join(self.files, "n.xlsx"), "holiday list.xlsx"); self.drop(os.path.join(self.files, "b.xlsx"), "broken.xlsx"); self.drop(os.path.join(self.files, "s.pdf"), "statement.pdf")
        out = self.pipe.handler(self.upload_event())["refresh"]
        self.assertEqual(self.read("site/data.js"), before)
        self.assertEqual(out["changed"], [])
        text = " | ".join(out["messages"])
        self.assertIn("holiday list.xlsx: not recognised", text)
        self.assertIn("broken.xlsx: recognised as eCW 361.05 claims but it could not be read", text)
        self.assertIn("statement.pdf: recognised as a bank statement", text)
        self.assertEqual(len(self.keys("rejected/")), 2)
        self.assertEqual(len(self.keys("pending/bank_statement/")), 1)
        self.assertEqual(self.keys("inbox/"), [])
        self.assertEqual(json.loads(self.read("status.json"))["messages"], out["messages"])

    def test_a_good_file_still_goes_through_next_to_a_bad_one(self):
        fixtures.broken_claims(os.path.join(self.files, "b.xlsx")); fixtures.denials(os.path.join(self.files, "d.xlsx"))
        self.drop(os.path.join(self.files, "b.xlsx"), "broken.xlsx"); self.drop(os.path.join(self.files, "d.xlsx"), "denials.xlsx")
        out = self.pipe.handler(self.upload_event())["refresh"]
        self.assertEqual(set(out["changed"]), {"data", "denials"})
        self.assertEqual(len(out["messages"]), 1)

    def test_the_admissions_tracker_fills_the_marketing_tab_with_counts_only(self):
        truth = fixtures.tracker(os.path.join(self.files, "t.xlsx"))
        self.drop(os.path.join(self.files, "t.xlsx"), "MF Patient Tracker.xlsx", by="marie@example.com")
        before = self.read("site/data.js")
        out = self.pipe.handler(self.upload_event())["refresh"]
        self.assertEqual((out["changed"], out["messages"]), (["tracker"], []))
        raw = self.read("site/inquiries.js").decode(); Q = js(raw, "window.INQUIRIES_DATA")
        self.assertEqual((Q["inquiries"], Q["outcomeTotal"]["Approved"]), (truth["n"], truth["approved"]))
        self.assertEqual(next(s["count"] for s in Q["steps"] if s["key"] == "first_appt"), truth["first"])
        self.assertEqual(Q["quality"]["inquiryDateToCheck"], 1)
        self.assertEqual(sum(c[3] for c in Q["cells"]["source"]), truth["n"])
        self.assertEqual(Q["by"]["county"]["Orange"], {k: v for k, v in Q["by"]["county"]["Orange"].items()})       # "orange" and "Orange" are one county
        self.assertNotIn("orange", Q["by"]["county"])
        for private in truth["private"]: self.assertNotIn(private, raw)             # no name, phone, e-mail or note leaves the workbook
        self.assertNotIn("@private.example", raw); self.assertNotIn("949-555", raw)
        self.assertEqual(self.read("site/data.js"), before)                           # billing figures untouched
        self.assertIn("current/tracker.xlsx", self.keys("current/")); self.assertEqual(len(self.keys("archive/tracker/")), 1)
        st = json.loads(self.read("status.json"))
        self.assertEqual((st["sources"]["tracker"]["by"], st["dataThrough"]["tracker"]), ("marie@example.com", st["sources"]["tracker"]["received"][:10]))

    def test_only_one_run_at_a_time(self):
        self.s3.put_object(Bucket=BUCKET, Key="locks/pipeline", Body=b"busy")
        out = self.pipe.handler({"mode": "refresh"})
        self.assertIn("skipped", out)
        self.assertIn("locks/pipeline", self.keys("locks/"))                    # someone else's lock is left alone

    def test_a_blocked_weekly_email_fails_loudly(self):
        self.s3.put_object(Bucket=BUCKET, Key="locks/pipeline", Body=b"busy")
        with self.assertRaises(RuntimeError):
            self.pipe.handler({"mode": "weekly", "week": "2026-11-23"})
        self.assertEqual(self.keys("reports/"), [])

    def test_weekly_email_is_sent_once(self):
        boto3.client("ses", region_name="us-west-2").verify_email_identity(EmailAddress="reports@example.com")
        dry = self.pipe.handler({"mode": "weekly", "week": "2026-11-23", "dryRun": True})["weekly"]
        self.assertEqual(dry["to"], ["one@example.com", "two@example.com"])
        self.assertFalse(dry["sent"])
        self.assertNotIn("reports/weekly_2026-11-23.sent", self.keys("reports/"))
        first = self.pipe.handler({"mode": "weekly", "week": "2026-11-23"})["weekly"]
        self.assertTrue(first["sent"]); self.assertIn("Nov", first["subject"])
        html = self.read("reports/weekly_2026-11-23.html").decode()
        self.assertIn("<table", html); self.assertIn("https://dashboard.example.com/", html)
        again = self.pipe.handler({"mode": "weekly", "week": "2026-11-23"})["weekly"]
        self.assertEqual((again["sent"], again["reason"]), (False, "already sent"))
        self.assertEqual(boto3.client("ses", region_name="us-west-2").get_send_statistics()["SendDataPoints"][0]["DeliveryAttempts"], 2)   # one e-mail, two recipients

    def test_the_sunday_evening_email_is_about_the_week_that_ends_that_day(self):
        day = datetime.date.fromisoformat
        self.assertEqual(self.pipe.report_week(day("2026-12-13")), day("2026-12-07"))     # Sunday: Monday of the same week
        self.assertEqual(self.pipe.report_week(day("2026-12-14")), day("2026-12-07"))     # a late run on Monday: still that week
        self.assertEqual(self.pipe.report_week(day("2026-12-19")), day("2026-12-07"))     # Saturday: the last full week

    # ---- the nightly download from eBO ----
    def ecw_connected(self, texts):
        """Stores an eCW user and puts a pretend eBO in place of the real one: it answers each report once, then with the column names only."""
        import ecw
        boto3.client("secretsmanager", region_name="us-west-2").create_secret(Name="helixona-dashboard/connect-ecw", SecretString=json.dumps({"url": "https://ebo.example.com/bi/", "user": "reports", "password": GOOD}))
        asked = []; ids = {spec["id"]: None for spec in ecw.reports("2026-12-09").values()}
        class PretendEbo:
            def __init__(self, url, user, password): assert (user, password) == ("reports", GOOD)
            def report(self, report_id, params):
                kind = next(k for k in texts if k in params_kind(report_id, params)); text = texts[kind]
                asked.append(kind); first = asked.count(kind) == 1
                return text if first else text.split("\n")[0] + "\n"
        def params_kind(report_id, params):
            daily = ("g1", "Appointment Date") in params
            return [k for k, spec in ecw.reports("2026-12-09").items() if spec["id"] == report_id and (k == "visits_daily") == daily and (k != "visits" or not daily)]
        real_session, real_reports = ecw.Session, ecw.reports
        ecw.Session = PretendEbo; ecw.reports = lambda today, start="2026-07-01": real_reports("2026-12-09", start)
        self.addCleanup(lambda: (setattr(ecw, "Session", real_session), setattr(ecw, "reports", real_reports)))
        return asked

    def test_the_nightly_download_feeds_the_dashboard(self):
        want = fixtures.claims(os.path.join(self.files, "c.xlsx")); days = fixtures.visits_daily(os.path.join(self.files, "vd.xlsx"))
        asked = self.ecw_connected({"claims": fixtures.ebo_text(os.path.join(self.files, "c.xlsx")), "visits_daily": fixtures.ebo_text(os.path.join(self.files, "vd.xlsx"))})
        out = self.pipe.handler({"mode": "ecw-report", "report": "claims"})
        self.assertEqual((out["report"], out["rows"]), ("claims", want["rows"]))
        self.assertGreater(asked.count("claims"), 1)                           # the period was asked for in pieces
        self.pipe.handler({"mode": "ecw-report", "report": "visits_daily"})
        names = self.keys("inbox/")
        self.assertEqual(len(names), 2); self.assertTrue(any(n.endswith("ecw_visits_daily_2026-07-01..2026-12-09.csv") for n in names))
        out = self.pipe.handler(self.upload_event())["refresh"]
        self.assertEqual(out["messages"], [])
        self.assertEqual(set(out["changed"]), {"data", "claims", "visits_daily"})
        D = js(self.read("site/data.js"), "window.BILLING_DATA")
        self.assertEqual(D["claimCount"], want["claims"])
        self.assertEqual(set(D["patientsByPayer"]), {str(i) for i in range(len(D["dims"]["payer"]))})      # counted per payer, not per week
        self.assertEqual((D["visits"]["daily"]["from"], D["visits"]["daily"]["to"]), ("2026-11-20", "2026-12-09"))      # from the first appointment to the last day in the file's name
        self.assertEqual(sum(v[0] for d in D["visits"]["daily"]["days"].values() for v in d.values()), days["attended"])
        self.assertGreater(D["visits"]["daily"]["active"]["count"], 0)       # individuals seen in the last 90 days of the report
        # the reports as received are offered to signed-in users, as files Excel opens (commas, not tabs)
        raw = {r["kind"]: r["file"] for r in json.loads(self.read("status.json"))["raw"]}
        self.assertEqual(raw["claims"], "private/raw/eCW_361.05_claims.csv")
        text = self.read(raw["claims"]).decode("utf-8-sig")
        self.assertNotIn("\t", text); self.assertEqual(len(text.strip().splitlines()), want["rows"] + 1)
        self.assertFalse([k for k in self.keys("site/") if "raw" in k])       # never next to the public pages
        self.assertIn("current/claims.csv", self.keys("current/"))
        self.assertIn("private/worklist.xlsx", self.keys("private/"))          # the worklist is rebuilt from the downloaded claims
        self.assertEqual(json.loads(self.read("status.json"))["sources"]["claims"]["by"], "nightly download from eCW")
        self.assertNotIn(b"Sample, Person", self.read("site/data.js"))

    def test_the_nightly_download_starts_one_run_per_report(self):
        self.ecw_connected({})
        started = []
        class Lambda:
            def invoke(self, **kw): started.append((kw["FunctionName"], kw["InvocationType"], json.loads(kw["Payload"])))
        real = self.pipe.boto3.client
        self.pipe.boto3.client = lambda name, *a, **k: Lambda() if name == "lambda" else real(name, *a, **k)
        self.addCleanup(lambda: setattr(self.pipe.boto3, "client", real))
        class Ctx: invoked_function_arn = "arn:aws:lambda:us-west-2:000000000000:function:helixona-dashboard-pipeline"
        out = self.pipe.handler({"mode": "ecw"}, Ctx())
        self.assertEqual(out["started"], ["claims", "aging", "denials", "visits", "visits_daily", "payments", "submissions", "schedule", "slots"])
        self.assertEqual([p for _, _, p in started], [{"mode": "ecw-report", "report": n} for n in out["started"]])
        self.assertTrue(all(kind == "Event" for _, kind, _ in started))

    def test_no_download_without_a_stored_user_and_a_failure_is_not_published(self):
        self.assertEqual(self.pipe.handler({"mode": "ecw"})["skipped"], "eCW is not connected")
        fixtures.claims(os.path.join(self.files, "c.xlsx"))
        self.ecw_connected({"claims": fixtures.ebo_text(os.path.join(self.files, "c.xlsx")).split("\n")[0] + "\n"})      # eBO answers with no rows
        before = self.read("site/data.js")
        with self.assertRaises(Exception): self.pipe.handler({"mode": "ecw-report", "report": "claims"})
        self.assertEqual(self.keys("inbox/"), []); self.assertEqual(self.read("site/data.js"), before)


if __name__ == "__main__":
    unittest.main()
