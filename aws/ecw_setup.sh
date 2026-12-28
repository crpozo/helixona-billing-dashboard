#!/usr/bin/env bash
# Stores the eCW user the dashboard downloads its reports with. Run by an administrator of the AWS account, in
# CloudShell, once (and again whenever that user's password changes):
#
#     cd ~/helixona-billing-dashboard && git pull && bash aws/ecw_setup.sh
#
# It asks for the address of the practice's eBO (eCW's report portal: the page that opens from Analytics > eBO Portal),
# the user and the password, checks that eBO accepts them, and keeps them in AWS Secrets Manager. What you type for the
# password is not shown and is never written to a file, the screen or the command history.
# Use a user created for this purpose, with access to the reports only, not a person's own account: every download
# is recorded in eCW under that name. From then on the reports are downloaded every night at 12:00 am California time.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=${CONFIG:-aws/config.env}
[ -f "$CONFIG" ] && { set -a; . "$CONFIG"; set +a; }
STACK=${STACK:-helixona-dashboard}
export AWS_DEFAULT_REGION=${REGION:-us-west-2} AWS_REGION=${REGION:-us-west-2} AWS_PAGER=""
ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null) || { echo "The AWS command line tool is not signed in."; exit 1; }
if [ -n "${EXPECTED_ACCOUNT:-}" ] && [ "$EXPECTED_ACCOUNT" != "$ACCOUNT" ]; then echo "This session is signed in to another AWS account ($ACCOUNT). Nothing was changed."; exit 1; fi
ID="$STACK/connect-ecw"

if [ "${1:-}" = "remove" ]; then
  aws secretsmanager delete-secret --secret-id "$ID" --force-delete-without-recovery >/dev/null && echo "Removed. The nightly download stops; the dashboard keeps its last data."
  exit 0
fi

echo "== eCW reports (eBO)"
read -r -p "   eBO address (https://....ecwcloud.com/bi/): " ECW_EBO_URL
read -r -p "   User: " ECW_BOT_USER
read -r -s -p "   Password (not shown): " ECW_BOT_PASSWORD; echo
[ -n "$ECW_EBO_URL" ] && [ -n "$ECW_BOT_USER" ] && [ -n "$ECW_BOT_PASSWORD" ] || { echo "   Incomplete; nothing was stored."; exit 1; }
[[ "$ECW_EBO_URL" =~ ^https://[A-Za-z0-9.-]+\.ecwcloud\.com/bi/?$ ]] || { echo "   That does not look like an eBO address (https://<name>.ecwcloud.com/bi/); nothing was stored."; exit 1; }
export ECW_EBO_URL ECW_BOT_USER ECW_BOT_PASSWORD

echo "   Checking with eBO ..."
python3 - <<'PY' || { echo "   Nothing was stored."; exit 1; }
import os, sys
sys.path.insert(0, "aws/pipeline")
import ecw
try:
    ecw.Session(os.environ["ECW_EBO_URL"], os.environ["ECW_BOT_USER"], os.environ["ECW_BOT_PASSWORD"])
except ecw.EcwError as e:
    sys.exit(f"   {e}")
print("   eBO accepted the sign-in.")
PY

python3 -c 'import json, os; print(json.dumps({"url": os.environ["ECW_EBO_URL"], "user": os.environ["ECW_BOT_USER"], "password": os.environ["ECW_BOT_PASSWORD"]}))' |
  if aws secretsmanager describe-secret --secret-id "$ID" >/dev/null 2>&1; then aws secretsmanager put-secret-value --secret-id "$ID" --secret-string file:///dev/stdin >/dev/null
  else aws secretsmanager create-secret --name "$ID" --description "Helixona dashboard: the eCW user that downloads the reports" --secret-string file:///dev/stdin >/dev/null; fi
unset ECW_BOT_PASSWORD
echo "   Stored."

FN="$STACK-pipeline"
read -r -p "Download the reports now, as a first run? [Y/n] " GO
if [[ ! "$GO" =~ ^[Nn] ]]; then
  aws lambda invoke --function-name "$FN" --invocation-type Event --cli-binary-format raw-in-base64-out --payload '{"mode": "ecw"}' /dev/null >/dev/null
  echo "Started. The five reports arrive over the next 10 minutes; the dashboard's Upload page shows each one as it is read."
fi
echo "From now on this runs by itself every night at 12:00 am California time."
