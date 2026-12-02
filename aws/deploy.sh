#!/usr/bin/env bash
# Creates or updates the Helixona dashboard in the AWS account you are signed in to.
# Run it from AWS CloudShell (or any shell with the AWS CLI, python3 and zip) at the top of this repository:
#
#     cp aws/config.example.env aws/config.env      # once, then fill it in
#     bash aws/deploy.sh
#
# It is safe to run again: it only changes what is different. It never overwrites the figures that are already
# in the bucket (data.js, checks.js); those belong to the refresh job once the dashboard is live.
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
export AWS_DEFAULT_REGION=$REGION AWS_PAGER=""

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
# By default the dashboard uses the accounts people already have for the Helixona AI Assistant (ai.helixona.com):
# same e-mail, same password, same authenticator app, managed in the Assistant's Administration page. Only members
# of the groups in ALLOWED_GROUPS may open the dashboard. Set SHARED_POOL_NAME= (empty) in the config to give the
# dashboard separate accounts of its own instead.
POOL_NAME=${SHARED_POOL_NAME-helixona-prod-users}
POOL_REGION=${SHARED_POOL_REGION:-us-east-1}
S_POOL="" S_ISSUER="" S_DOMAIN="" S_PREFIX="" S_CLIENT="" S_SECRET="" GROUPS_ALLOWED=""
cog() { aws cognito-idp --region "$POOL_REGION" "$@"; }
if [ -n "$POOL_NAME" ]; then
  GROUPS_ALLOWED=${ALLOWED_GROUPS-dashboard}
  S_POOL=$(cog list-user-pools --max-results 60 --query "UserPools[?Name=='$POOL_NAME'].Id | [0]" --output text)
  if [ -z "$S_POOL" ] || [ "$S_POOL" = "None" ]; then
    echo "The sign-in directory \"$POOL_NAME\" is not in this AWS account ($ACCOUNT, $POOL_REGION). Nothing was changed."
    echo "Either the Assistant lives in another AWS account or its directory has another name. Directories found here:"
    cog list-user-pools --max-results 60 --query 'UserPools[].Name' --output text
    exit 1
  fi
  S_PREFIX=$(cog describe-user-pool --user-pool-id "$S_POOL" --query 'UserPool.Domain' --output text)
  [ -n "$S_PREFIX" ] && [ "$S_PREFIX" != "None" ] || { echo "The directory \"$POOL_NAME\" has no sign-in page address. Nothing was changed."; exit 1; }
  S_DOMAIN="$S_PREFIX.auth.$POOL_REGION.amazoncognito.com"
  S_ISSUER="https://cognito-idp.$POOL_REGION.amazonaws.com/$S_POOL"
  echo "   Sign-in: the Helixona AI Assistant accounts (directory \"$POOL_NAME\", $POOL_REGION)."
  echo "   The dashboard is registered there as one more application; nothing about the Assistant itself is changed."
  [ -z "$GROUPS_ALLOWED" ] && echo "   Everyone with an account may open the dashboard." || echo "   Only members of these groups may open the dashboard: $GROUPS_ALLOWED"
else
  echo "   Sign-in: accounts of its own, separate from every other Helixona tool."
fi

if [ "${YES:-}" != "1" ]; then
  [ -t 0 ] || { echo "Run this in a terminal to confirm, or set YES=1."; exit 1; }
  read -r -p "Create or update the dashboard \"$STACK\" at $DOMAIN in this account? [y/N] " OK
  [[ "$OK" =~ ^[Yy] ]] || { echo "Stopped. Nothing was created."; exit 0; }
fi

if [ -n "$S_POOL" ]; then
  S_CLIENT=$(cog list-user-pool-clients --user-pool-id "$S_POOL" --max-results 60 --query "UserPoolClients[?ClientName=='$STACK'].ClientId | [0]" --output text)
  if [ -z "$S_CLIENT" ] || [ "$S_CLIENT" = "None" ]; then
    # (written as one JSON request so that no version of the AWS tool tries to open the https:// addresses in it)
    REQUEST=$(python3 - "$S_POOL" "$STACK" "$DOMAIN" <<'PY'
import json, sys
pool, name, domain = sys.argv[1:4]
print(json.dumps({"UserPoolId": pool, "ClientName": name, "GenerateSecret": True,
    "AllowedOAuthFlowsUserPoolClient": True, "AllowedOAuthFlows": ["code"], "AllowedOAuthScopes": ["openid", "email", "profile"],
    "CallbackURLs": [f"https://{domain}/oauth2/idpresponse"], "LogoutURLs": [f"https://{domain}/"], "SupportedIdentityProviders": ["COGNITO"],
    "ExplicitAuthFlows": ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"], "PreventUserExistenceErrors": "ENABLED", "EnableTokenRevocation": True,
    "AccessTokenValidity": 60, "IdTokenValidity": 60, "RefreshTokenValidity": 12,
    "TokenValidityUnits": {"AccessToken": "minutes", "IdToken": "minutes", "RefreshToken": "hours"}}))
PY
)
    S_CLIENT=$(cog create-user-pool-client --cli-input-json "$REQUEST" --query UserPoolClient.ClientId --output text)
    echo "   registered the dashboard with the directory"
  fi
  S_SECRET=$(cog describe-user-pool-client --user-pool-id "$S_POOL" --client-id "$S_CLIENT" --query UserPoolClient.ClientSecret --output text)
  for g in $(tr ',' ' ' <<<"$GROUPS_ALLOWED"); do
    cog get-group --user-pool-id "$S_POOL" --group-name "$g" >/dev/null 2>&1 || {
      cog create-group --user-pool-id "$S_POOL" --group-name "$g" --description "May open the Helixona company overview dashboard" >/dev/null
      echo "   created the group \"$g\" in the directory"; }
  done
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
cp aws/site/handler.py build/site/
cp aws/pipeline/handler.py build/pipeline/
cp scripts/build_data.py scripts/build_checks.py scripts/build_worklist.py scripts/weekly_report.py scripts/report_to_html.py build/pipeline/scripts/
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
# A first attempt that failed leaves an empty shell behind, plus the two things the template never deletes on its own
# (the bucket and the sign-in directory). They are removed here only if they are empty; anything with content is left alone.
STATE=$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackStatus' --output text 2>/dev/null || echo NONE)
if [ "$STATE" = "ROLLBACK_COMPLETE" ]; then
  say "The previous first attempt did not finish. Clearing what it left before trying again"
  aws cloudformation delete-stack --stack-name "$STACK"
  aws cloudformation wait stack-delete-complete --stack-name "$STACK"
  aws s3 rb "s3://$STACK-data-$ACCOUNT" >/dev/null 2>&1 && echo "   removed the empty bucket" || true
  for pool in $(aws cognito-idp list-user-pools --max-results 60 --query "UserPools[?Name=='$STACK-users'].Id" --output text); do
    if [ "$(aws cognito-idp list-users --user-pool-id "$pool" --limit 1 --query 'length(Users)' --output text)" = "0" ]; then
      aws cognito-idp update-user-pool --user-pool-id "$pool" --deletion-protection INACTIVE
      aws cognito-idp delete-user-pool --user-pool-id "$pool" && echo "   removed the empty sign-in directory $pool"
    fi
  done
fi

say "Creating or updating the stack (the first time takes about five minutes)"
if ! aws cloudformation deploy --stack-name "$STACK" --template-file aws/template.yaml \
  --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset \
  --parameter-overrides \
    "DomainName=$DOMAIN" "CertificateArn=$CERT" "VpcId=$VPC" "SubnetIds=$SUBNETS" \
    "CognitoDomainPrefix=${COGNITO_PREFIX:-$STACK-${ACCOUNT: -6}}" \
    "RequireMfa=${REQUIRE_MFA:-true}" "SessionSeconds=${SESSION_SECONDS:-28800}" "AllowedCidr=${ALLOWED_CIDR:-0.0.0.0/0}" \
    "ArtifactBucket=$ART" "SiteCodeKey=$SITE_KEY" "PipelineCodeKey=$PIPE_KEY" \
    "SesFrom=$SES_FROM" "SesRegion=${SES_REGION:-}" "ReportTo=${REPORT_TO:-}" "AlertTo=${ALERT_TO:-}" \
    "WeeklyEmail=${WEEKLY_EMAIL:-disabled}" "ChecksFeedUrl=${CHECKS_FEED_URL:-}" \
    "SharedIssuer=$S_ISSUER" "SharedDomain=$S_DOMAIN" "SharedClientId=$S_CLIENT" "SharedClientSecret=$S_SECRET" "AllowedGroups=$GROUPS_ALLOWED" \
    "EntraTenantId=${ENTRA_TENANT_ID:-}" "EntraClientId=${ENTRA_CLIENT_ID:-}" "EntraClientSecret=${ENTRA_CLIENT_SECRET:-}"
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
for f in data.js checks.js finance.js; do
  [ -f "$f" ] || continue
  if aws s3api head-object --bucket "$BUCKET" --key "site/$f" >/dev/null 2>&1; then echo "   $f: kept the one already in the bucket"
  else aws s3 cp --quiet "$f" "s3://$BUCKET/site/$f"; echo "   $f: seeded from the repository"; fi
done

# ---- 6. the look of the sign-in page: Helixona's logo and colours instead of the plain AWS page ----
# Every step is checked. If one fails, the sign-in page stays as it was (plain but working).
# With the Assistant's directory only the dashboard's own sign-in page is styled; the Assistant is not touched.
modern_style() {      # $1 directory, $2 application: logo and colours for the newer kind of sign-in page
  local id
  python3 - > build/login-assets.json <<'PY' || return 1
import base64, json
logo = base64.b64encode(open("logo-on-light.png", "rb").read()).decode()
print(json.dumps([{"Category": "FORM_LOGO", "ColorMode": "LIGHT", "Extension": "PNG", "Bytes": logo}]))
PY
  id=$(cog describe-managed-login-branding-by-client --user-pool-id "$1" --client-id "$2" \
         --query 'ManagedLoginBranding.ManagedLoginBrandingId' --output text 2>/dev/null || true)
  if [ -n "$id" ] && [ "$id" != "None" ]; then
    cog update-managed-login-branding --user-pool-id "$1" --managed-login-branding-id "$id" \
      --settings file://aws/login-style.json --assets file://build/login-assets.json >/dev/null || return 1
  else
    cog create-managed-login-branding --user-pool-id "$1" --client-id "$2" \
      --settings file://aws/login-style.json --assets file://build/login-assets.json >/dev/null || {
        echo "   Helixona's style was not accepted (reason above); using the standard modern style instead."
        cog create-managed-login-branding --user-pool-id "$1" --client-id "$2" --use-cognito-provided-values >/dev/null || return 1; }
  fi
}
classic_style() {     # $1 directory, $2 application: the older kind of sign-in page takes a logo and a few colours
  cog set-ui-customization --user-pool-id "$1" --client-id "$2" --css "$(cat aws/login-classic.css)" --image-file fileb://logo-on-dark.png >/dev/null && return 0
  echo "   The full style was not accepted (reason above); applying the logo and the main colours only."
  cog set-ui-customization --user-pool-id "$1" --client-id "$2" --image-file fileb://logo-on-dark.png \
    --css ".banner-customizable {background-color: #050505;} .submitButton-customizable {color: #121212; background-color: #d4b77a;} .submitButton-customizable:hover {color: #121212; background-color: #c9a961;}" >/dev/null
}
style_sign_in() {
  local pool client version
  if [ -n "$S_POOL" ]; then     # the Assistant's directory: follow whichever kind of page it already uses
    version=$(cog describe-user-pool-domain --domain "$S_PREFIX" --query 'DomainDescription.ManagedLoginVersion' --output text 2>/dev/null || echo 1)
    if [ "$version" = "2" ]; then modern_style "$S_POOL" "$S_CLIENT"; else classic_style "$S_POOL" "$S_CLIENT"; fi
  else                          # the dashboard's own directory: style it, then switch it to the newer pages
    POOL_REGION=$REGION
    pool=$(out UserPoolId) && [ -n "$pool" ] && [ "$pool" != "None" ] || return 1
    client=$(cog list-user-pool-clients --user-pool-id "$pool" --query 'UserPoolClients[0].ClientId' --output text) || return 1
    modern_style "$pool" "$client" || return 1
    cog update-user-pool-domain --domain "${COGNITO_PREFIX:-$STACK-${ACCOUNT: -6}}" --user-pool-id "$pool" --managed-login-version 2 >/dev/null || return 1
  fi
}
say "Styling the sign-in page"
if style_sign_in; then echo "   done"
else echo "   The sign-in page keeps its plain look for now (reason above). Signing in works the same."; fi

say "Done"
cat <<MSG
Dashboard      $(out DashboardUrl)
Upload page    $(out UploadPage)

Still to do by hand
 1. DNS: add a CNAME record   $DOMAIN  ->  $(out LoadBalancerAddress)
    (in the DNS provider: type CNAME, name "${DOMAIN%%.*}", value the address after the arrow)
 2. Give people access:       bash aws/add_user.sh person@helixona.com another@helixona.com
    $( [ -n "$S_POOL" ] && echo "(they sign in with their Helixona AI Assistant account; this adds them to the group that may open the dashboard)" || echo "(each one receives an e-mail with a temporary password)" )
 3. Monday e-mail from AWS is "${WEEKLY_EMAIL:-disabled}". Switch the old Monday job off first, then set
    WEEKLY_EMAIL=enabled in $CONFIG and run this script again.
MSG
