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
: "${DOMAIN:?Set DOMAIN in $CONFIG}"
: "${SES_FROM:?Set SES_FROM in $CONFIG}"
[[ "$STACK" =~ ^[a-z][a-z0-9-]{2,22}$ ]] || { echo "STACK must be 3-23 lowercase letters, digits or dashes."; exit 1; }
export AWS_DEFAULT_REGION=$REGION AWS_PAGER=""

say() { printf '\n== %s\n' "$*"; }
out() { aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
say "Account $ACCOUNT, region $REGION, stack $STACK"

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
                                 --query 'sort_by(Subnets,&AvailabilityZone)[].SubnetId' --output text | tr -s '[:space:]' '\n' | grep . | head -2 | paste -sd, -)
[ "$(tr ',' '\n' <<<"$SUBNETS" | grep -c .)" -ge 2 ] || { echo "Two public subnets are needed; found: '$SUBNETS'. Set SUBNET_IDS in $CONFIG."; exit 1; }

# ---- 3. package the two functions ----
say "Packaging the code"
rm -rf build && mkdir -p build/site build/pipeline/scripts
cp aws/site/handler.py build/site/
cp aws/pipeline/handler.py build/pipeline/
cp scripts/build_data.py scripts/build_checks.py scripts/build_worklist.py scripts/weekly_report.py scripts/report_to_html.py build/pipeline/scripts/
python3 -m pip install --quiet --upgrade --target build/pipeline -r aws/pipeline/requirements.txt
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

say "Done"
cat <<MSG
Dashboard      $(out DashboardUrl)
Upload page    $(out UploadPage)

Still to do by hand
 1. DNS: add a CNAME record   $DOMAIN  ->  $(out LoadBalancerAddress)
 2. Give people access:       bash aws/add_user.sh person@helixona.com another@helixona.com
 3. Monday e-mail from AWS is "${WEEKLY_EMAIL:-disabled}". Switch the old Monday job off first, then set
    WEEKLY_EMAIL=enabled in $CONFIG and run this script again.
MSG
