#!/usr/bin/env bash
# Creates or updates the Helixona dashboard in the AWS account you are signed in to.
#
# The very first time, and whenever the sign-in settings change, an administrator runs  bash aws/admin_setup.sh
# (it registers the dashboard with the directory of accounts and then calls this script). After that this script is
# enough, and with automatic deployment switched on GitHub runs it by itself on every change.
#
#     cp aws/config.example.env aws/config.env      # once, then fill it in
#     bash aws/deploy.sh
#
# It is safe to run again: it only changes what is different. The eCW figures (data.js, unless AWS has newer; checks.js) are published from
# the repository each time; finance.js and inquiries.js belong to the refresh job in AWS and are never overwritten.
set -euo pipefail
cd "$(dirname "$0")/.."

CONFIG=${CONFIG:-aws/config.env}
[ -f "$CONFIG" ] || { echo "Copy aws/config.example.env to $CONFIG and fill it in first."; exit 1; }
set -a; . "$CONFIG"; set +a

STACK=${STACK:-helixona-dashboard}
REGION=${REGION:-us-west-2}
MISSING=""
[ -n "${DOMAIN:-}" ] || MISSING="$MISSING DOMAIN"
[ -n "${SES_FROM:-}" ] || MISSING="$MISSING SES_FROM"
if [ -n "$MISSING" ]; then
  echo "Nothing was created. Open $CONFIG, fill in:$MISSING"
  echo "and run this script again. Each setting is explained in that file."
  exit 1
fi
[[ "$STACK" =~ ^[a-z][a-z0-9-]{2,22}$ ]] || { echo "STACK must be 3-23 lowercase letters, digits or dashes."; exit 1; }
export AWS_DEFAULT_REGION=$REGION AWS_REGION=$REGION AWS_PAGER=""

say() { printf '\n== %s\n' "$*"; }
out() { aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

# ---- 0. which AWS account is this? Nothing is created before a person has seen it and said yes. ----
command -v aws >/dev/null || { echo "The AWS command line tool is not installed here. AWS CloudShell has it ready."; exit 1; }
ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null) || {
  echo "The AWS command line tool is not signed in. Sign in (or set AWS_PROFILE in $CONFIG) and run this again."; exit 1; }
WHO=$(aws sts get-caller-identity --query Arn --output text)
NAME=$(aws iam list-account-aliases --query 'AccountAliases[0]' --output text 2>/dev/null || true); [ "$NAME" != "None" ] || NAME=""
say "AWS account $ACCOUNT${NAME:+ ($NAME)}, region $REGION, signed in as ${WHO##*:}"
if [ -n "${EXPECTED_ACCOUNT:-}" ] && [ "$EXPECTED_ACCOUNT" != "$ACCOUNT" ]; then
  echo "$CONFIG says the dashboard belongs in account $EXPECTED_ACCOUNT, but this session is signed in to $ACCOUNT. Nothing was created."; exit 1
fi
# The sender is the quickest sign of being in the right account: it has to be verified there.
ADDRESS=$(sed -E 's/.*<([^>]+)>.*/\1/' <<<"$SES_FROM")
if ! aws sesv2 get-email-identity --region "${SES_REGION:-$REGION}" --email-identity "$ADDRESS" >/dev/null 2>&1 &&
   ! aws sesv2 get-email-identity --region "${SES_REGION:-$REGION}" --email-identity "${ADDRESS##*@}" >/dev/null 2>&1; then
  echo "   Note: $ADDRESS is not a verified sender in this account and region. If this is the wrong account, stop here."
fi

# ---- who signs in: one Helixona account for everything ----
# People use the account they already have for the Helixona AI Assistant (ai.helixona.com). The dashboard shows its
# own sign-in screen and checks the account against that directory. This script only LOOKS UP where things are; the
# dashboard's registration in the directory and its secret are created once by an administrator (aws/admin_setup.sh).
POOL_NAME=${SHARED_POOL_NAME:-helixona-prod-users}
POOL_REGION=${SHARED_POOL_REGION:-us-east-1}
GROUPS_ALLOWED=${ALLOWED_GROUPS-dashboard}
cog() { aws cognito-idp --region "$POOL_REGION" "$@"; }
S_POOL=$(cog list-user-pools --max-results 60 --query "UserPools[?Name=='$POOL_NAME'].Id | [0]" --output text)
if [ -z "$S_POOL" ] || [ "$S_POOL" = "None" ]; then
  echo "The directory of Helixona accounts \"$POOL_NAME\" is not in this AWS account ($ACCOUNT, $POOL_REGION). Nothing was changed."
  echo "Either the Assistant lives in another AWS account or its directory has another name. Directories found here:"
  cog list-user-pools --max-results 60 --query 'UserPools[].Name' --output text
  exit 1
fi
S_CLIENT=$(cog list-user-pool-clients --user-pool-id "$S_POOL" --max-results 60 --query "UserPoolClients[?ClientName=='$STACK'].ClientId | [0]" --output text)
SECRET_ARN=$(aws secretsmanager describe-secret --secret-id "$STACK/sign-in" --query ARN --output text 2>/dev/null || true)
if [ -z "$S_CLIENT" ] || [ "$S_CLIENT" = "None" ] || [ -z "$SECRET_ARN" ] || [ "$SECRET_ARN" = "None" ]; then
  echo "The dashboard is not registered with the directory of accounts yet. Nothing was changed."
  echo "An administrator of the AWS account does that once with:   bash aws/admin_setup.sh"
  exit 1
fi
# If the cap on the dashboard's roles exists (it comes with automatic deployment), every role gets it.
BOUNDARY="arn:aws:iam::$ACCOUNT:policy/$STACK-boundary"
aws iam get-policy --policy-arn "$BOUNDARY" >/dev/null 2>&1 || BOUNDARY=""
echo "   Sign-in: the Helixona AI Assistant accounts (directory \"$POOL_NAME\", $POOL_REGION)."
[ -z "$GROUPS_ALLOWED" ] && echo "   Everyone with an account may open the dashboard." || echo "   Only members of these groups may open the dashboard: $GROUPS_ALLOWED"

if [ "${YES:-}" != "1" ]; then
  [ -t 0 ] || { echo "Run this in a terminal to confirm, or set YES=1."; exit 1; }
  read -r -p "Create or update the dashboard \"$STACK\" at $DOMAIN in this account? [y/N] " OK
  [[ "$OK" =~ ^[Yy] ]] || { echo "Stopped. Nothing was created."; exit 0; }
fi

# ---- 1. certificate for the address ----
CERT=${CERTIFICATE_ARN:-}
if [ -z "$CERT" ]; then
  CERT=$(aws acm list-certificates --certificate-statuses ISSUED PENDING_VALIDATION \
           --query "CertificateSummaryList[?DomainName=='$DOMAIN'].CertificateArn | [0]" --output text)
fi
if [ -z "$CERT" ] || [ "$CERT" = "None" ]; then
  say "Requesting a certificate for $DOMAIN"
  CERT=$(aws acm request-certificate --domain-name "$DOMAIN" --validation-method DNS --query CertificateArn --output text)
  sleep 10
fi
if [ "$(aws acm describe-certificate --certificate-arn "$CERT" --query Certificate.Status --output text)" != "ISSUED" ]; then
  say "One DNS record is needed before going on"
  echo "Ask whoever manages the DNS of the domain to add this record. It proves the address belongs to Helixona:"
  aws acm describe-certificate --certificate-arn "$CERT" \
    --query 'Certificate.DomainValidationOptions[0].ResourceRecord.{Type:Type,Name:Name,Value:Value}' --output table
  echo "A few minutes after the record exists the certificate is issued. Then run this script again."
  exit 0
fi

# ---- 2. network: the account's default network unless told otherwise ----
VPC=${VPC_ID:-}
[ -n "$VPC" ] || VPC=$(aws ec2 describe-vpcs --filters Name=is-default,Values=true --query 'Vpcs[0].VpcId' --output text)
[ -n "$VPC" ] && [ "$VPC" != "None" ] || { echo "This account has no default network. Set VPC_ID and SUBNET_IDS (two public subnets) in $CONFIG."; exit 1; }
SUBNETS=${SUBNET_IDS:-}
# Two zones are enough, and each extra one adds a public address that is billed by the hour.
[ -n "$SUBNETS" ] || SUBNETS=$(aws ec2 describe-subnets --filters Name=vpc-id,Values="$VPC" Name=default-for-az,Values=true \
                                 --query 'sort_by(Subnets,&AvailabilityZone)[].SubnetId' --output text | tr -s '[:space:]' '\n' | grep . | sed -n '1,2p' | paste -sd, -)
[ "$(tr ',' '\n' <<<"$SUBNETS" | grep -c .)" -ge 2 ] || { echo "Two public subnets are needed; found: '$SUBNETS'. Set SUBNET_IDS in $CONFIG."; exit 1; }

# ---- 3. package the two functions ----
say "Packaging the code"
rm -rf build && mkdir -p build/site build/pipeline/scripts
cp aws/site/handler.py aws/site/auth.py aws/shared/connections.py build/site/
cp aws/pipeline/handler.py aws/pipeline/pulls.py aws/pipeline/ecw.py aws/shared/connections.py build/pipeline/
cp scripts/build_data.py scripts/build_checks.py scripts/build_worklist.py scripts/build_tracker.py scripts/build_finance.py scripts/build_finance_xlsx.py scripts/build_bank.py scripts/weekly_report.py scripts/report_to_html.py build/pipeline/scripts/
# (--no-warn-conflicts: these packages go into the function's folder, not into this machine's Python)
python3 -m pip install --quiet --upgrade --no-warn-conflicts --disable-pip-version-check --target build/pipeline -r aws/pipeline/requirements.txt
find build -name '__pycache__' -type d -prune -exec rm -rf {} +
(cd build/site && zip -qr ../site.zip .)
(cd build/pipeline && zip -qr ../pipeline.zip .)
hash_of() { python3 -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest()[:16])" "$1"; }
SITE_KEY="code/site-$(hash_of build/site.zip).zip"
PIPE_KEY="code/pipeline-$(hash_of build/pipeline.zip).zip"

ART="$STACK-artifacts-$ACCOUNT"
if ! aws s3api head-bucket --bucket "$ART" >/dev/null 2>&1; then
  if [ "$REGION" = "us-east-1" ]; then aws s3api create-bucket --bucket "$ART" >/dev/null
  else aws s3api create-bucket --bucket "$ART" --create-bucket-configuration "LocationConstraint=$REGION" >/dev/null; fi
  aws s3api put-public-access-block --bucket "$ART" \
    --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
fi
aws s3 cp --quiet build/site.zip "s3://$ART/$SITE_KEY"
aws s3 cp --quiet build/pipeline.zip "s3://$ART/$PIPE_KEY"

# ---- 4. create or update everything ----
# A first attempt that failed leaves an empty shell behind, plus the bucket, which the template never deletes on its
# own. It is removed here only if it is empty; a bucket with content is left alone.
STATE=$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)
if [ "$STATE" = "ROLLBACK_COMPLETE" ]; then
  say "The previous first attempt did not finish. Clearing what it left before trying again"
  aws cloudformation delete-stack --stack-name "$STACK"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK"
  aws s3 rb "s3://$STACK-data-$ACCOUNT" >/dev/null 2>&1 && echo "   removed the empty bucket" || true
fi

say "Creating or updating the stack (the first time takes about five minutes)"
if ! aws cloudformation deploy --stack-name "$STACK" --template-file aws/template.yaml \
  --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --parameter-overrides \
    "DomainName=$DOMAIN" "CertificateArn=$CERT" "VpcId=$VPC" "SubnetIds=$SUBNETS" \
    "AuthPoolId=$S_POOL" "AuthPoolRegion=$POOL_REGION" "AuthClientId=$S_CLIENT" "SignInSecretArn=$SECRET_ARN" "AllowedGroups=$GROUPS_ALLOWED" "FinanceGroups=${FINANCE_GROUPS-finance}" "ClaimsGroups=${CLAIMS_GROUPS-claims}" \
    "PermissionsBoundaryArn=$BOUNDARY" \
    "SessionSeconds=${SESSION_SECONDS:-43200}" "SessionIdleSeconds=${SESSION_IDLE_SECONDS:-7200}" "TrustDeviceDays=${TRUST_DEVICE_DAYS:-365}" "AllowedCidr=${ALLOWED_CIDR:-0.0.0.0/0}" \
    "ArtifactBucket=$ART" "SiteCodeKey=$SITE_KEY" "PipelineCodeKey=$PIPE_KEY" \
    "SesFrom=$SES_FROM" "SesRegion=${SES_REGION:-}" "ReportTo=${REPORT_TO:-}" "AlertTo=${ALERT_TO:-}" "ClaimsReminderTo=${CLAIMS_REMINDER_TO:-}" \
    "WeeklyEmail=${WEEKLY_EMAIL:-disabled}" "ChecksFeedUrl=${CHECKS_FEED_URL:-}"
then
  say "The stack could not be created or updated. What AWS reported:"
  aws cloudformation describe-stack-events --stack-name "$STACK" --max-items 60 \
    --query "StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason]" --output text | head -8 || true
  echo "Nothing that was already working has been changed. Fix the cause above and run this script again."
  exit 1
fi

# ---- 5. the pages. The figures are only seeded when the bucket has none. ----
BUCKET=$(out BucketName)
[ -n "$BUCKET" ] && [ "$BUCKET" != "None" ] || { echo "The stack reports no bucket; stopping before publishing anything."; exit 1; }
say "Publishing the pages to the private bucket"
for f in index.html logo-on-dark.png logo-on-light.png; do aws s3 cp --quiet "$f" "s3://$BUCKET/site/$f"; done
aws s3 cp --quiet aws/upload.html "s3://$BUCKET/site/upload.html"
aws s3 cp --quiet aws/connections.html "s3://$BUCKET/site/connections.html"
aws s3 cp --quiet --recursive aws/public "s3://$BUCKET/site/public"      # the sign-in screen, its fonts and the QR-code script
aws s3 cp --quiet logo-on-dark.png "s3://$BUCKET/site/public/logo.png"
# Which version is live, readable without signing in at /public/version.json (the code itself is public; no figures in it).
VERSION=$(git rev-parse --short HEAD 2>/dev/null || echo unknown)
printf '{"commit": "%s", "deployed": "%s"}\n' "$VERSION" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  | aws s3 cp --quiet --content-type application/json - "s3://$BUCKET/site/public/version.json"
echo "   version $VERSION"
# The eCW figures are refreshed inside AWS every night (the download from eBO). The repository's copy (totals only, no
# patient detail) is published only when it is newer than what the bucket has, so a deployment never turns the data back.
# The repository's file replaces the live one only when none of its reports is older than the live one's and at least one is newer
# (the nightly download refreshes the reports one by one, and some nights only some arrive). A live file that cannot be read is kept.
fresher() { python3 - "$1" "$2" <<'PY'
import json, sys
def dates(p):
    s = open(p, encoding="utf-8").read(); d = json.loads(s[s.index("{"):s.rindex("}") + 1]); v = d.get("visits") or {}
    return {"claims": d.get("asOf"), "aging": (d.get("aging") or {}).get("asOf"), "visits": v.get("asOf"), "denials": (d.get("denials") or {}).get("asOf"),
            "payments": (d.get("payments") or {}).get("asOf"), "schedule": (v.get("booking") or {}).get("to"), "submissions": (d.get("submissions") or {}).get("asOf")}
mine = dates(sys.argv[1])
try: live = dates(sys.argv[2])
except Exception as e: print(f"keep: the live file could not be read ({type(e).__name__})"); sys.exit(0)
older = [k for k in mine if str(mine[k] or "") < str(live[k] or "")]; newer = [k for k in mine if str(mine[k] or "") > str(live[k] or "")]
show = lambda ks: ", ".join(f"{k} {mine[k] or 'none'} vs live {live[k] or 'none'}" for k in ks)
if older: print("keep: the live file is newer for " + show(older))
elif newer: print("publish: newer for " + show(newer))
else: print("keep: the same dates as the live file")
PY
}
if [ -f data.js ]; then
  aws s3 cp --quiet "s3://$BUCKET/site/data.js" build/live_data.js 2>/dev/null || rm -f build/live_data.js
  if [ ! -s build/live_data.js ]; then VERDICT="publish: there is no data file in the bucket yet"; else VERDICT=$(fresher data.js build/live_data.js) || VERDICT="keep: the two files could not be compared"; fi
  if [[ "$VERDICT" == publish:* ]]; then
    aws s3 cp --quiet --content-type "application/javascript; charset=utf-8" --cache-control no-store data.js "s3://$BUCKET/site/data.js"; echo "   data.js: published from the repository (${VERDICT#publish: })"
  else echo "   data.js: kept the one already in the bucket (${VERDICT#keep: })"; fi
  # the bank figures are loaded by hand into the repository's file: when they reach further than the live ones, they alone are
  # carried into the live file, so a newer nightly build is not replaced by an older one
  if [ -s build/live_data.js ] && [[ "$VERDICT" != publish:* ]]; then
    if python3 - data.js build/live_data.js build/merged_data.js <<'PY'
import json, sys
def load(p):
    s = open(p, encoding="utf-8").read(); i = s.index("window.BILLING_DATA = ") + 22; return s[:i], json.loads(s[i:s.rindex(";")])
(_, mine), (head, live) = load(sys.argv[1]), load(sys.argv[2])
a, b = (mine.get("bank") or {}).get("lastDate") or "", (live.get("bank") or {}).get("lastDate") or ""
if not a > b: sys.exit(1)
live["bank"] = mine["bank"]
open(sys.argv[3], "w", encoding="utf-8").write(head + json.dumps(live, separators=(",", ":")) + ";\n")
PY
    then aws s3 cp --quiet --content-type "application/javascript; charset=utf-8" --cache-control no-store build/merged_data.js "s3://$BUCKET/site/data.js"; echo "   data.js: bank figures updated from the repository"; fi
    rm -f build/merged_data.js
  fi
  rm -f build/live_data.js
fi
for f in checks.js; do
  [ -f "$f" ] || continue
  aws s3 cp --quiet --content-type "application/javascript; charset=utf-8" --cache-control no-store "$f" "s3://$BUCKET/site/$f"; echo "   $f: published from the repository"
done
# These two are filled inside AWS (QuickBooks and the tracker workbook): never overwritten from here.
for f in finance.js inquiries.js; do
  [ -f "$f" ] || continue
  if aws s3api head-object --bucket "$BUCKET" --key "site/$f" >/dev/null 2>&1; then echo "   $f: kept the one already in the bucket"
  else aws s3 cp --quiet "$f" "s3://$BUCKET/site/$f"; echo "   $f: seeded from the repository"; fi
done

say "Done"
cat <<MSG
Dashboard      $(out DashboardUrl)
Upload page    $(out UploadPage)

Still to do by hand
 1. DNS: add a CNAME record   $DOMAIN  ->  $(out LoadBalancerAddress)
    (in the DNS provider: type CNAME, name "${DOMAIN%%.*}", value the address after the arrow)
 2. Give people access:       bash aws/add_user.sh person@helixona.com another@helixona.com
    (they sign in with their Helixona AI Assistant account; this adds them to the group that may open the dashboard)
 3. Weekly e-mail from AWS is "${WEEKLY_EMAIL:-disabled}". Switch the old Monday job off first, then set
    WEEKLY_EMAIL=enabled in $CONFIG and run this script again.
MSG
