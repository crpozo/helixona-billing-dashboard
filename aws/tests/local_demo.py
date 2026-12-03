"""The whole thing on a laptop: sign-in, the private site, the upload page and the refresh job, with a pretend AWS.

    python3 -m pip install "moto[server]" openpyxl boto3
    python3 aws/tests/local_demo.py            # then open http://127.0.0.1:8080

Made-up accounts (aws/tests/fake_directory.py). The authenticator code is always 123456.
    karina@example.com / Correct-Horse-9!      may open the dashboard
    nurse@example.com  / Correct-Horse-9!      a correct account without access
    new@example.com    / Temporary-123456!     first sign-in: new password, then authenticator setup

Files dropped on the upload page are processed a couple of seconds later, the way the bucket's upload notification
does it in AWS. Nothing leaves the machine; everything is forgotten when the script stops. Use made-up reports here
(aws/tests/fixtures.py writes some), not real exports.
"""
import base64, http.server, importlib.util, os, sys, threading, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__)); AWS_DIR = os.path.dirname(HERE); REPO = os.path.dirname(AWS_DIR)
PORT = int(os.environ.get("PORT", "8080")); AWS_PORT = int(os.environ.get("S3_PORT", "5001"))
BUCKET = "helixona-dashboard-data-000000000000"
sys.path[:0] = [HERE, os.path.join(AWS_DIR, "site"), os.path.join(AWS_DIR, "pipeline"), os.path.join(AWS_DIR, "shared")]
import fake_directory

os.environ.update(DATA_BUCKET=BUCKET, S3_ENDPOINT_URL=f"http://127.0.0.1:{AWS_PORT}", DYNAMODB_ENDPOINT_URL=f"http://127.0.0.1:{AWS_PORT}", SECRETS_ENDPOINT_URL=f"http://127.0.0.1:{AWS_PORT}",
                  SCRIPTS_DIR=os.path.join(REPO, "scripts"), WORK_DIR=os.path.join(os.environ.get("TMPDIR", "/tmp"), "hx-demo-work"), LOCK_WAIT_SECONDS="0",
                  AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing", AWS_DEFAULT_REGION="us-west-2", AWS_REGION="us-west-2",
                  SES_FROM="reports@example.com", HELIXONA_DASHBOARD_URL=f"http://127.0.0.1:{PORT}/", SITE_URL=f"http://127.0.0.1:{PORT}",
                  AUTH_POOL_ID=fake_directory.POOL, AUTH_POOL_REGION="us-east-1", AUTH_CLIENT_ID=fake_directory.CLIENT, ALLOWED_GROUPS="dashboard",
                  SESSION_TABLE="helixona-dashboard-sessions", SIGN_IN_SECRET_ID="helixona-dashboard/sign-in", INSECURE_COOKIES="1",
                  CONNECT_PREFIX="helixona-dashboard/connect-",
                  SESSION_IDLE_SECONDS=os.environ.get("SESSION_IDLE_SECONDS", "900"), SESSION_TRUST_DAYS=os.environ.get("SESSION_TRUST_DAYS", "30"))
os.environ.pop("AWS_SESSION_TOKEN", None)

import boto3
from moto.server import ThreadedMotoServer


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path); mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); return mod


def main():
    ThreadedMotoServer(port=AWS_PORT, verbose=False).start()
    s3 = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT_URL"], region_name="us-west-2")
    s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "us-west-2"})
    s3.put_bucket_cors(Bucket=BUCKET, CORSConfiguration={"CORSRules": [{"AllowedOrigins": ["*"], "AllowedMethods": ["POST"], "AllowedHeaders": ["*"]}]})
    for f in ("index.html", "data.js", "checks.js", "finance.js", "inquiries.js", "logo-on-dark.png", "logo-on-light.png"):
        s3.upload_file(os.path.join(REPO, f), BUCKET, "site/" + f)
    s3.upload_file(os.path.join(AWS_DIR, "upload.html"), BUCKET, "site/upload.html")
    s3.upload_file(os.path.join(AWS_DIR, "connections.html"), BUCKET, "site/connections.html")
    s3.upload_file(os.path.join(REPO, "logo-on-dark.png"), BUCKET, "site/public/logo.png")
    for root, _, names in os.walk(os.path.join(AWS_DIR, "public")):
        for n in names:
            full = os.path.join(root, n); s3.upload_file(full, BUCKET, "site/public/" + os.path.relpath(full, os.path.join(AWS_DIR, "public")))
    boto3.client("dynamodb", endpoint_url=os.environ["DYNAMODB_ENDPOINT_URL"], region_name="us-west-2").create_table(
        TableName="helixona-dashboard-sessions", BillingMode="PAY_PER_REQUEST",
        AttributeDefinitions=[{"AttributeName": "id", "AttributeType": "S"}], KeySchema=[{"AttributeName": "id", "KeyType": "HASH"}])
    boto3.client("secretsmanager", endpoint_url=os.environ["SECRETS_ENDPOINT_URL"], region_name="us-west-2").create_secret(
        Name="helixona-dashboard/sign-in", SecretString='{"clientSecret": "%s"}' % fake_directory.SECRET)
    import auth
    auth.IDP = auth.ADMIN = fake_directory.Directory()       # the accounts are made up
    site = load("site_handler", os.path.join(AWS_DIR, "site", "handler.py"))
    pipe = load("pipeline_handler", os.path.join(AWS_DIR, "pipeline", "handler.py"))

    class Front(http.server.BaseHTTPRequestHandler):
        """Stands in for the load balancer: turns a browser request into the event the site function receives."""
        def answer(self):
            u = urllib.parse.urlsplit(self.path)
            query = {k: [v] for k, v in (p.split("=", 1) if "=" in p else (p, "") for p in u.query.split("&") if p)}
            headers = {k.lower(): [v] for k, v in self.headers.items()}; headers["x-forwarded-for"] = [self.client_address[0]]
            n = int(self.headers.get("Content-Length") or 0)
            event = {"httpMethod": self.command, "path": u.path, "multiValueQueryStringParameters": query, "multiValueHeaders": headers}
            if n: event.update(body=base64.b64encode(self.rfile.read(n)).decode(), isBase64Encoded=True)
            r = site.handler(event)
            data = base64.b64decode(r["body"]) if r.get("isBase64Encoded") else r["body"].encode()
            self.send_response(r["statusCode"])
            for k, vs in r["multiValueHeaders"].items():
                for v in vs: self.send_header(k, v)
            self.send_header("Content-Length", str(len(data))); self.end_headers()
            if self.command != "HEAD": self.wfile.write(data)
        do_GET = do_HEAD = do_POST = answer
        def log_message(self, *a): pass

    def watch_inbox():      # in AWS the bucket starts the job when a file arrives; here we look every two seconds
        while True:
            time.sleep(2)
            try:
                if s3.list_objects_v2(Bucket=BUCKET, Prefix="inbox/").get("KeyCount"):
                    time.sleep(1); pipe.handler({"Records": [{"eventSource": "aws:s3"}]})
            except Exception as e:
                print("refresh failed:", repr(e))

    threading.Thread(target=watch_inbox, daemon=True).start()
    print(f"Dashboard:   http://127.0.0.1:{PORT}/\nUpload page: http://127.0.0.1:{PORT}/upload\nCtrl-C to stop.", flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Front).serve_forever()


if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: sys.exit(0)
