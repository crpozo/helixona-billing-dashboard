"""A stand-in for the directory of Helixona accounts (Amazon Cognito), for the tests and the local demo.

It behaves like the real one for the calls the dashboard makes, and it checks every call against AWS's own definition
of the service, so a misspelt parameter fails here instead of in production. Accounts and passwords are made up.
"""
import base64, json, secrets

import botocore.session
from botocore.exceptions import ClientError
from botocore.validate import ParamValidator

MODEL = botocore.session.get_session().get_service_model("cognito-idp")
NAMES = {"initiate_auth": "InitiateAuth", "respond_to_auth_challenge": "RespondToAuthChallenge", "associate_software_token": "AssociateSoftwareToken",
         "verify_software_token": "VerifySoftwareToken", "forgot_password": "ForgotPassword", "confirm_forgot_password": "ConfirmForgotPassword",
         "describe_user_pool_client": "DescribeUserPoolClient", "admin_get_user": "AdminGetUser", "admin_list_groups_for_user": "AdminListGroupsForUser"}
POOL, CLIENT, SECRET = "us-east-1_TESTPOOL1", "testclient123", "test-secret-value"
CODE = "123456"          # what every made-up authenticator shows


def fail(code, message="x"):
    raise ClientError({"Error": {"Code": code, "Message": message}}, "Fake")


class Directory:
    def __init__(self):
        self.users = {
            "karina@example.com": {"sub": "u-karina", "password": "Correct-Horse-9!", "groups": ["staff", "dashboard"], "mfa": True, "enabled": True, "name": "Karina Example"},
            "nurse@example.com": {"sub": "u-nurse", "password": "Correct-Horse-9!", "groups": ["staff"], "mfa": True, "enabled": True, "name": "Nurse Example"},
            "new@example.com": {"sub": "u-new", "password": "Temporary-123456!", "groups": ["staff", "dashboard"], "mfa": False, "enabled": True, "name": "New Person", "temporary": True},
        }
        self.sessions = {}      # challenge session -> (email, stage)
        self.calls = []
        self.reset_codes = {}
        self.down = False       # True makes the administrative calls fail, as when the directory cannot be reached

    def _check(self, method, kwargs):
        report = ParamValidator().validate(kwargs, MODEL.operation_model(NAMES[method]).input_shape)
        assert not report.has_errors(), f"{method}: {report.generate_report()}"
        self.calls.append(method)

    def _hash_ok(self, username, given):
        import hashlib, hmac
        return given == base64.b64encode(hmac.new(SECRET.encode(), (username + CLIENT).encode(), hashlib.sha256).digest()).decode()

    def _token(self, email):
        u = self.users[email]; enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
        payload = {"sub": u["sub"], "cognito:username": u["sub"], "email": email, "name": u["name"], "aud": CLIENT, "token_use": "id",
                   "iss": f"https://cognito-idp.us-east-1.amazonaws.com/{POOL}"}
        if u["groups"]: payload["cognito:groups"] = u["groups"]
        return {"AuthenticationResult": {"IdToken": f"{enc({'alg': 'RS256'})}.{enc(payload)}.sig", "AccessToken": "a", "RefreshToken": "r"}}

    def _next(self, email):
        u = self.users[email]; s = secrets.token_urlsafe(24)
        if u.get("temporary"): self.sessions[s] = (email, "new-password"); return {"ChallengeName": "NEW_PASSWORD_REQUIRED", "Session": s}
        if not u["mfa"]: self.sessions[s] = (email, "mfa-setup"); return {"ChallengeName": "MFA_SETUP", "Session": s}
        self.sessions[s] = (email, "mfa"); return {"ChallengeName": "SOFTWARE_TOKEN_MFA", "Session": s}

    # ---- the public sign-in calls ----
    def initiate_auth(self, **kw):
        self._check("initiate_auth", kw); p = kw["AuthParameters"]; email = p["USERNAME"]; u = self.users.get(email)
        assert kw["AuthFlow"] == "USER_PASSWORD_AUTH" and kw["ClientId"] == CLIENT
        if not self._hash_ok(email, p.get("SECRET_HASH")): fail("NotAuthorizedException", "Unable to verify secret hash for client")
        if not u or u["password"] != p["PASSWORD"]: fail("NotAuthorizedException", "Incorrect username or password.")
        if not u["enabled"]: fail("NotAuthorizedException", "User is disabled.")
        return self._next(email)

    def respond_to_auth_challenge(self, **kw):
        self._check("respond_to_auth_challenge", kw); r = kw["ChallengeResponses"]; found = self.sessions.pop(kw["Session"], None)
        if not found: fail("NotAuthorizedException", "Invalid session for the user, session is expired.")
        email, stage = found; u = self.users[email]
        if r["USERNAME"] != email or not self._hash_ok(email, r.get("SECRET_HASH")): fail("NotAuthorizedException", "Incorrect username or password.")
        if kw["ChallengeName"] == "NEW_PASSWORD_REQUIRED" and stage == "new-password":
            if len(r["NEW_PASSWORD"]) < 12: self.sessions[kw["Session"]] = found; fail("InvalidPasswordException", "Password does not conform to policy")
            u["password"] = r["NEW_PASSWORD"]; u.pop("temporary"); return self._next(email)
        if kw["ChallengeName"] == "SOFTWARE_TOKEN_MFA" and stage == "mfa":
            if r["SOFTWARE_TOKEN_MFA_CODE"] != CODE: self.sessions[kw["Session"]] = found; fail("CodeMismatchException", "Invalid code received for user")
            return self._token(email)
        if kw["ChallengeName"] == "MFA_SETUP" and stage == "mfa-verified":
            u["mfa"] = True; return self._token(email)
        fail("InvalidParameterException", "Unexpected challenge")

    def associate_software_token(self, **kw):
        self._check("associate_software_token", kw); found = self.sessions.pop(kw["Session"], None)
        if not found or found[1] != "mfa-setup": fail("NotAuthorizedException", "Invalid session for the user, session is expired.")
        s = secrets.token_urlsafe(24); self.sessions[s] = (found[0], "mfa-associated")
        return {"SecretCode": "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP", "Session": s}

    def verify_software_token(self, **kw):
        self._check("verify_software_token", kw); found = self.sessions.get(kw["Session"])
        if not found or found[1] != "mfa-associated": fail("NotAuthorizedException", "Invalid session for the user, session is expired.")
        if kw["UserCode"] != CODE: fail("EnableSoftwareTokenMFAException", "Code mismatch")
        self.sessions.pop(kw["Session"]); s = secrets.token_urlsafe(24); self.sessions[s] = (found[0], "mfa-verified")
        return {"Status": "SUCCESS", "Session": s}

    def forgot_password(self, **kw):
        self._check("forgot_password", kw)
        if kw["Username"] not in self.users: fail("UserNotFoundException", "User does not exist.")
        self.reset_codes[kw["Username"]] = "654321"; return {}

    def confirm_forgot_password(self, **kw):
        self._check("confirm_forgot_password", kw)
        if self.reset_codes.get(kw["Username"]) != kw["ConfirmationCode"]: fail("CodeMismatchException", "Invalid verification code provided")
        if len(kw["Password"]) < 12: fail("InvalidPasswordException", "Password does not conform to policy")
        self.users[kw["Username"]]["password"] = kw["Password"]; self.reset_codes.pop(kw["Username"]); return {}

    # ---- the calls that need the function's own permissions ----
    def describe_user_pool_client(self, **kw):
        self._check("describe_user_pool_client", kw); assert kw == {"UserPoolId": POOL, "ClientId": CLIENT}
        return {"UserPoolClient": {"ClientId": CLIENT, "ClientSecret": SECRET}}

    def _by_sub(self, username):
        for email, u in self.users.items():
            if u["sub"] == username or email == username: return u
        fail("UserNotFoundException", "User does not exist.")

    def admin_get_user(self, **kw):
        self._check("admin_get_user", kw)
        if self.down: fail("ServiceUnavailableException", "down")
        return {"Username": kw["Username"], "Enabled": self._by_sub(kw["Username"])["enabled"]}

    def admin_list_groups_for_user(self, **kw):
        self._check("admin_list_groups_for_user", kw)
        if self.down: fail("ServiceUnavailableException", "down")
        return {"Groups": [{"GroupName": g} for g in self._by_sub(kw["Username"])["groups"]]}
