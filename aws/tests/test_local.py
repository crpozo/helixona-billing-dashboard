"""Tests for the two functions, run on a laptop against a pretend AWS (moto). No AWS account is touched.

    python3 -m pip install moto openpyxl boto3
    python3 -m unittest discover -s aws/tests -v

The reports used here are made up (aws/tests/fixtures.py). The figures the dashboard starts from are the repository's
own data.js and checks.js, which hold totals only.
"""
import base64, gzip, importlib.util, json, os, shutil, sys, tempfile, unittest

HERE = os.path.dirname(os.path.abspath(__file__)); AWS_DIR = os.path.dirname(HERE); REPO = os.path.dirname(AWS_DIR)
TMP = tempfile.mkdtemp(prefix="hx-test-")
BUCKET = "helixona-dashboard-data-000000000000"
os.environ.update(DATA_BUCKET=BUCKET, WORK_DIR=os.path.join(TMP, "work"), SCRIPTS_DIR=os.path.join(REPO, "scripts"),
                  AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_DEFAULT_REGION="us-west-2", AWS_REGION="us-west-2",
                  SES_FROM="reports@example.com", SES_REGION="us-west-2", ALERT_TO="", LOCK_WAIT_SECONDS="0",
                  HELIXONA_REPORT_TO="one@example.com, two@example.com", HELIXONA_DASHBOARD_URL="https://dashboard.example.com/",
                  SITE_URL="https://dashboard.example.com", COGNITO_DOMAIN="example.auth.us-west-2.amazoncognito.com", COGNITO_CLIENT_ID="client123")
for k in ("AWS_SESSION_TOKEN", "AWS_PROFILE", "S3_ENDPOINT_URL", "CHECKS_FEED_URL"): os.environ.pop(k, None)

import boto3
from moto import mock_aws

sys.path.insert(0, HERE)
import fixtures


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod


def get(site, path, query=None, headers=None, method="GET"):
    """One request the way the load balancer delivers it (every header and parameter as a list)."""
    return site.handler({"httpMethod": method, "path": path,
                         "multiValueQueryStringParameters": {k: [v] for k, v in (query or {}).items()},
                         "multiValueHeaders": {k: [v] for k, v in (headers or {}).items()}})


def body(resp, gz=False):
    raw = base64.b64decode(resp["body"]); return gzip.decompress(raw) if gz else raw


def js(text, var):
    text = text if isinstance(text, str) else text.decode(); i = text.index(var + " = ") + len(var) + 3
    return json.loads(text[i:text.rindex(";")])


class Base(unittest.TestCase):
    def setUp(self):
        self.mock = mock_aws(); self.mock.start()
        self.s3 = boto3.client("s3", region_name="us-west-2")
        self.s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "us-west-2"})
        for f in ("index.html", "data.js", "checks.js"):
            self.s3.upload_file(os.path.join(REPO, f), BUCKET, "site/" + f)
        self.s3.upload_file(os.path.join(AWS_DIR, "upload.html"), BUCKET, "site/upload.html")
        self.site = load("site_handler", os.path.join(AWS_DIR, "site", "handler.py"))
        self.pipe = load("pipeline_handler", os.path.join(AWS_DIR, "pipeline", "handler.py"))
        self.files = os.path.join(TMP, "files"); shutil.rmtree(self.files, ignore_errors=True); os.makedirs(self.files)

    def tearDown(self):
        self.mock.stop()

    def drop(self, local, name, by="tester@example.com"):
        """What the upload page does: put a file in the inbox."""
        self.s3.upload_file(local, BUCKET, "inbox/20261201T100000_" + name, ExtraArgs={"Metadata": {"uploaded-by": by}})

    def keys(self, prefix):
        return [o["Key"] for o in self.s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix).get("Contents", [])]

    def read(self, key):
        return self.s3.get_object(Bucket=BUCKET, Key=key)["Body"].read()

    def upload_event(self):
        return {"Records": [{"eventSource": "aws:s3"}]}


class SiteTests(Base):
    def test_pages_and_files(self):
        r = get(self.site, "/")
        self.assertEqual(r["statusCode"], 200)
        self.assertIn(b"Company overview", body(r))
        h = r["multiValueHeaders"]
        self.assertTrue(h["Content-Type"][0].startswith("text/html"))
        self.assertIn("frame-ancestors 'none'", h["Content-Security-Policy"][0])
        self.assertEqual(h["Cache-Control"], ["no-store"])
        r = get(self.site, "/data.js", headers={"accept-encoding": "gzip, br"})
        self.assertEqual(r["statusCode"], 200)
        self.assertEqual(r["multiValueHeaders"]["Content-Encoding"], ["gzip"])
        self.assertLess(len(r["body"]), 1_000_000, "a Lambda behind a load balancer may answer with at most 1 MB")
        with open(os.path.join(REPO, "data.js"), "rb") as f: self.assertEqual(body(r, gz=True), f.read())
        self.assertIn(b"Drop the reports here", body(get(self.site, "/upload")))
        self.assertEqual(body(get(self.site, "/", method="HEAD")), b"")

    def test_large_file_is_handed_out_as_a_short_private_link(self):
        self.s3.put_object(Bucket=BUCKET, Key="private/big.xlsx", Body=os.urandom(1_200_000))
        r = get(self.site, "/private/big.xlsx")
        self.assertEqual(r["statusCode"], 302)
        self.assertIn("X-Amz-Expires=60", r["multiValueHeaders"]["Location"][0])

    def test_nothing_outside_the_public_folders_is_served(self):
        self.s3.put_object(Bucket=BUCKET, Key="inbox/secret.xlsx", Body=b"x")
        self.s3.put_object(Bucket=BUCKET, Key="current/claims.xlsx", Body=b"x")
        for path in ("/inbox/secret.xlsx", "/current/claims.xlsx", "/archive/claims/a.xlsx", "/status.json", "/site/index.html", "/locks/pipeline"):
            self.assertEqual(get(self.site, path)["statusCode"], 404, path)
        for path in ("/../inbox/secret.xlsx", "/%2e%2e/inbox/secret.xlsx", "/private/../inbox/secret.xlsx", "//inbox/secret.xlsx"):
            self.assertIn(get(self.site, path)["statusCode"], (400, 404), path)
        self.assertEqual(get(self.site, "/does-not-exist.js")["statusCode"], 404)
        self.assertEqual(get(self.site, "/", method="POST")["statusCode"], 405)

    def test_upload_form(self):
        token = "x." + base64.urlsafe_b64encode(json.dumps({"email": "karina@example.com"}).encode()).decode().rstrip("=") + ".y"
        r = get(self.site, "/api/upload-url", {"name": "361.05%20Financial%20Analysis.xlsx"}, {"x-amzn-oidc-data": token})
        self.assertEqual(r["statusCode"], 200)
        form = json.loads(body(r))
        self.assertRegex(form["key"], r"^inbox/\d{8}T\d{6}_361\.05 Financial Analysis\.xlsx$")
        self.assertEqual(form["fields"]["x-amz-meta-uploaded-by"], "karina@example.com")
        self.assertEqual(form["url"], f"https://{BUCKET}.s3.us-west-2.amazonaws.com/")
        policy = json.loads(base64.b64decode(form["fields"]["policy"]))
        self.assertIn(["content-length-range", 1, 60 * 1024 * 1024], policy["conditions"])
        self.assertIn({"key": form["key"]}, policy["conditions"])
        for bad in ("virus.exe", "page.html", "", "..%2F..%2Fsite%2Findex.html"):
            self.assertEqual(get(self.site, "/api/upload-url", {"name": bad})["statusCode"], 400, bad)
        # a name that tries to climb out of the inbox is flattened, never obeyed
        key = json.loads(body(get(self.site, "/api/upload-url", {"name": "..%2F..%2Fsite%2Fdata.xlsx"})))["key"]
        self.assertRegex(key, r"^inbox/\d{8}T\d{6}_data\.xlsx$")
        self.assertEqual(json.loads(body(get(self.site, "/api/me", headers={"x-amzn-oidc-data": token}))), {"email": "karina@example.com"})

    def test_status_and_sign_out(self):
        self.assertIsNone(json.loads(body(get(self.site, "/api/status")))["refreshedAt"])
        r = get(self.site, "/logout")
        self.assertEqual(r["statusCode"], 302)
        self.assertEqual(len(r["multiValueHeaders"]["Set-Cookie"]), 4)
        self.assertTrue(all("Max-Age=0" in c for c in r["multiValueHeaders"]["Set-Cookie"]))
        self.assertEqual(r["multiValueHeaders"]["Location"], ["https://example.auth.us-west-2.amazoncognito.com/logout?client_id=client123&logout_uri=https%3A%2F%2Fdashboard.example.com%2F"])
        # a plain (single-value) event is answered in the same shape
        r = self.site.handler({"httpMethod": "GET", "path": "/api/me", "headers": {}})
        self.assertIn("headers", r); self.assertNotIn("multiValueHeaders", r)


class SharedAccountTests(Base):
    """One account for everything: the dashboard signs people in with another tool's directory and lets in only some groups."""
    def setUp(self):
        os.environ["ALLOWED_GROUPS"] = "dashboard, finance"
        super().setUp()

    def tearDown(self):
        os.environ.pop("ALLOWED_GROUPS", None); super().tearDown()

    def tokens(self, email, groups):
        enc = lambda d: "x." + base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=") + ".y"
        access = {"sub": "1", "cognito:groups": groups} if groups is not None else {"sub": "1"}
        return {"x-amzn-oidc-data": enc({"email": email}), "x-amzn-oidc-accesstoken": enc(access)}

    def test_members_of_an_allowed_group_get_in(self):
        for groups in (["dashboard"], ["staff", "finance"]):
            self.assertEqual(get(self.site, "/", headers=self.tokens("karina@example.com", groups))["statusCode"], 200, groups)
        self.assertEqual(get(self.site, "/data.js", headers={**self.tokens("karina@example.com", ["dashboard"]), "accept-encoding": "gzip"})["statusCode"], 200)

    def test_everyone_else_is_told_plainly_and_gets_nothing(self):
        for groups in (["staff"], ["admin", "staff"], [], None):
            h = self.tokens("nurse@example.com", groups)
            r = get(self.site, "/", headers=h)
            self.assertEqual(r["statusCode"], 403, groups)
            page = body(r).decode()
            self.assertIn("nurse@example.com", page); self.assertIn("No access to the company overview", page)
            self.assertNotIn("BILLING_DATA", page)
            for path in ("/data.js", "/checks.js", "/upload", "/private/worklist.xlsx", "/reports/weekly_2026-11-23.html", "/api/status", "/api/upload-url", "/api/me"):
                self.assertEqual(get(self.site, path, {"name": "a.xlsx"}, h)["statusCode"], 403, (groups, path))
        self.assertEqual(get(self.site, "/")["statusCode"], 403)                       # no token at all
        self.assertEqual(get(self.site, "/logout", headers=self.tokens("nurse@example.com", ["staff"]))["statusCode"], 302)   # they can still sign out

    def test_a_crafted_name_cannot_inject_markup_into_the_page(self):
        r = get(self.site, "/", headers=self.tokens('<script>alert(1)</script>@example.com', ["staff"]))
        self.assertNotIn("<script>", body(r).decode())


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

    def test_only_one_run_at_a_time(self):
        self.s3.put_object(Bucket=BUCKET, Key="locks/pipeline", Body=b"busy")
        out = self.pipe.handler({"mode": "refresh"})
        self.assertIn("skipped", out)
        self.assertIn("locks/pipeline", self.keys("locks/"))                    # someone else's lock is left alone

    def test_a_blocked_monday_email_fails_loudly(self):
        self.s3.put_object(Bucket=BUCKET, Key="locks/pipeline", Body=b"busy")
        with self.assertRaises(RuntimeError):
            self.pipe.handler({"mode": "weekly", "week": "2026-11-23"})
        self.assertEqual(self.keys("reports/"), [])

    def test_monday_email_is_sent_once(self):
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


if __name__ == "__main__":
    unittest.main()
