#!/usr/bin/env bash
# Registers the dashboard with QuickBooks and/or Microsoft 365. Run by an administrator of the AWS account, once per
# service (and again if a secret is renewed):
#
#     cd ~/helixona-billing-dashboard && git pull && bash aws/connect_setup.sh
#
# It asks for the values each service gave when the dashboard was registered there (aws/README.md, "Connections",
# has the steps) and stores them in AWS Secrets Manager. What you type for a secret is not shown and is never
# written to a file, the screen or the command history. Press Enter at a question to skip that service.
# After this, the "Connect" buttons appear on the dashboard's Connections page.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=${CONFIG:-aws/config.env}
[ -f "$CONFIG" ] && { set -a; . "$CONFIG"; set +a; }
STACK=${STACK:-helixona-dashboard}
export AWS_DEFAULT_REGION=${REGION:-us-west-2} AWS_REGION=${REGION:-us-west-2} AWS_PAGER=""      # CloudShell sets AWS_REGION to the console region, and that one wins
DOMAIN=${DOMAIN:-dashboard.helixona.com}
ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null) || { echo "The AWS command line tool is not signed in."; exit 1; }
if [ -n "${EXPECTED_ACCOUNT:-}" ] && [ "$EXPECTED_ACCOUNT" != "$ACCOUNT" ]; then echo "This session is signed in to another AWS account ($ACCOUNT). Nothing was changed."; exit 1; fi

store() {   # $1 service; the new values arrive in the environment as NEW_* and are merged into what is already stored
  local id="$STACK/connect-$1" old
  old=$(aws secretsmanager get-secret-value --secret-id "$id" --query SecretString --output text 2>/dev/null || echo '{}')
  OLD="$old" python3 -c '
import json, os
d = json.loads(os.environ.get("OLD") or "{}")
for k, env in (("clientId", "NEW_ID"), ("clientSecret", "NEW_SECRET"), ("tenantId", "NEW_TENANT")):
    if os.environ.get(env): d[k] = os.environ[env].strip()
print(json.dumps(d))' | if aws secretsmanager describe-secret --secret-id "$id" >/dev/null 2>&1; then aws secretsmanager put-secret-value --secret-id "$id" --secret-string file:///dev/stdin >/dev/null
                           else aws secretsmanager create-secret --name "$id" --description "Helixona dashboard: connection to $1" --secret-string file:///dev/stdin >/dev/null; fi
}

echo "== QuickBooks (developer.intuit.com > your app > Keys & credentials > Production)"
echo "   Redirect URI to register there:  https://$DOMAIN/connect/quickbooks/callback"
read -r -p "   Client ID (Enter to skip): " NEW_ID
if [ -n "$NEW_ID" ]; then
  read -r -s -p "   Client secret (not shown): " NEW_SECRET; echo
  [ -n "$NEW_SECRET" ] || { echo "   No secret given; QuickBooks was not changed."; NEW_ID=""; }
fi
if [ -n "$NEW_ID" ]; then NEW_ID="$NEW_ID" NEW_SECRET="$NEW_SECRET" NEW_TENANT="" store quickbooks; echo "   stored"; else store quickbooks; fi
unset NEW_ID NEW_SECRET

echo "== Microsoft 365 (entra.microsoft.com > App registrations > your app)"
echo "   Redirect URI to register there (type Web):  https://$DOMAIN/connect/microsoft/callback"
read -r -p "   Directory (tenant) ID (Enter to skip): " NEW_TENANT
if [ -n "$NEW_TENANT" ]; then
  read -r -p "   Application (client) ID: " NEW_ID
  read -r -s -p "   Client secret value (not shown): " NEW_SECRET; echo
  [ -n "$NEW_ID" ] && [ -n "$NEW_SECRET" ] || { echo "   Incomplete; Microsoft 365 was not changed."; NEW_TENANT=""; }
fi
if [ -n "$NEW_TENANT" ]; then NEW_ID="$NEW_ID" NEW_SECRET="$NEW_SECRET" NEW_TENANT="$NEW_TENANT" store microsoft; echo "   stored"; else NEW_ID="" NEW_SECRET="" NEW_TENANT="" store microsoft; fi
unset NEW_ID NEW_SECRET NEW_TENANT

echo
echo "Done. Open https://$DOMAIN/connections, sign in, and press Connect for each service."
