#!/usr/bin/env bash
# One-time setup by an administrator of Helixona's AWS account (run it again only if the sign-in settings change).
#
#     cd ~/helixona-billing-dashboard && git pull && bash aws/admin_setup.sh
#
# What it does, in this order:
#   1. Registers the dashboard as one more application in the directory of Helixona accounts (the Assistant's),
#      for password sign-in through the dashboard's own server, and makes sure the "dashboard" group exists.
#      Nothing about the Assistant itself is changed.
#   2. Stores the secret of that registration where only the dashboard can read it (AWS Secrets Manager).
#   3. If you say yes: switches on automatic deployment, so that changes pushed to the repository's main branch are
#      applied by GitHub without anybody typing commands. See "Automatic deployment" in aws/README.md for exactly
#      what that is allowed to do.
#   4. Deploys the dashboard now (aws/deploy.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=${CONFIG:-aws/config.env}
[ -f "$CONFIG" ] || { echo "Copy aws/config.example.env to $CONFIG and fill it in first."; exit 1; }
set -a; . "$CONFIG"; set +a
STACK=${STACK:-helixona-dashboard}
REGION=${REGION:-us-west-2}
REPOSITORY=${GITHUB_REPOSITORY_NAME:-crpozo/helixona-billing-dashboard}
POOL_NAME=${SHARED_POOL_NAME:-helixona-prod-users}
POOL_REGION=${SHARED_POOL_REGION:-us-east-1}
GROUPS_ALLOWED=${ALLOWED_GROUPS-dashboard}
export AWS_DEFAULT_REGION=$REGION AWS_REGION=$REGION AWS_PAGER=""      # CloudShell sets AWS_REGION to the console region, and that one wins
say() { printf '\n== %s\n' "$*"; }
cog() { aws cognito-idp --region "$POOL_REGION" "$@"; }

ACCOUNT=$(aws sts get-caller-identity --query Account --output text 2>/dev/null) || { echo "The AWS command line tool is not signed in."; exit 1; }
WHO=$(aws sts get-caller-identity --query Arn --output text)
say "AWS account $ACCOUNT, region $REGION, signed in as ${WHO##*:}"
if [ -n "${EXPECTED_ACCOUNT:-}" ] && [ "$EXPECTED_ACCOUNT" != "$ACCOUNT" ]; then
  echo "$CONFIG says the dashboard belongs in account $EXPECTED_ACCOUNT, but this session is signed in to $ACCOUNT. Nothing was changed."; exit 1
fi
S_POOL=$(cog list-user-pools --max-results 60 --query "UserPools[?Name=='$POOL_NAME'].Id | [0]" --output text)
[ -n "$S_POOL" ] && [ "$S_POOL" != "None" ] || { echo "The directory of Helixona accounts \"$POOL_NAME\" is not in this AWS account ($POOL_REGION). Nothing was changed."; exit 1; }

AUTO=${AUTO_DEPLOY:-}
# Automatic deployment that is already switched on is kept up to date without asking again.
if [ -z "$AUTO" ] && aws cloudformation describe-stacks --stack-name "$STACK-ci" >/dev/null 2>&1; then AUTO=yes; fi
if [ "${YES:-}" != "1" ]; then
  [ -t 0 ] || { echo "Run this in a terminal to confirm, or set YES=1 (and AUTO_DEPLOY=yes or no)."; exit 1; }
  read -r -p "Register the dashboard \"$STACK\" with the directory \"$POOL_NAME\" and deploy it at $DOMAIN? [y/N] " OK
  [[ "$OK" =~ ^[Yy] ]] || { echo "Stopped. Nothing was changed."; exit 0; }
  if [ -z "$AUTO" ]; then
    echo
    echo "Automatic deployment: GitHub may then apply changes pushed to $REPOSITORY (branch main) by itself."
    echo "It can only change the dashboard's own resources in $REGION; it cannot change the Assistant, accounts or itself."
    read -r -p "Switch automatic deployment on? [y/N] " OK
    [[ "$OK" =~ ^[Yy] ]] && AUTO=yes || AUTO=no
  fi
fi

# ---- 1. the dashboard's registration in the directory ----
say "Registering the dashboard with the directory of accounts"
S_CLIENT=$(cog list-user-pool-clients --user-pool-id "$S_POOL" --max-results 60 --query "UserPoolClients[?ClientName=='$STACK'].ClientId | [0]" --output text)
registration() {      # $1 = the existing registration's id, or nothing to describe a new one. One JSON request, the same on every run.
  python3 - "$S_POOL" "$STACK" "${1:-}" <<'PY'
import json, sys
pool, name, client = sys.argv[1:4]
r = {"UserPoolId": pool, "ClientName": name, "ExplicitAuthFlows": ["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
     "AllowedOAuthFlowsUserPoolClient": False, "SupportedIdentityProviders": ["COGNITO"], "PreventUserExistenceErrors": "ENABLED", "EnableTokenRevocation": True,
     "AccessTokenValidity": 15, "IdTokenValidity": 15, "RefreshTokenValidity": 1, "TokenValidityUnits": {"AccessToken": "minutes", "IdToken": "minutes", "RefreshToken": "hours"}}
r.update({"ClientId": client} if client else {"GenerateSecret": True})
print(json.dumps(r))
PY
}
if [ -z "$S_CLIENT" ] || [ "$S_CLIENT" = "None" ]; then
  S_CLIENT=$(cog create-user-pool-client --cli-input-json "$(registration)" --query UserPoolClient.ClientId --output text); echo "   registered"
else
  cog update-user-pool-client --cli-input-json "$(registration "$S_CLIENT")" >/dev/null; echo "   registration brought up to date"
fi
for g in $(tr ',' ' ' <<<"$GROUPS_ALLOWED"); do
  cog get-group --user-pool-id "$S_POOL" --group-name "$g" >/dev/null 2>&1 || {
    cog create-group --user-pool-id "$S_POOL" --group-name "$g" --description "May open the Helixona company overview dashboard" >/dev/null
    echo "   created the group \"$g\""; }
done

# ---- 2. its secret, where only the dashboard can read it ----
# The value goes from the directory into the secret store through a pipe: it is never printed, written to a file,
# or put on a command line.
store_secret() {
  cog describe-user-pool-client --user-pool-id "$S_POOL" --client-id "$S_CLIENT" --query UserPoolClient.ClientSecret --output text \
    | python3 -c 'import json,sys; print(json.dumps({"clientSecret": sys.stdin.read().strip()}))' \
    | aws secretsmanager "$@" --secret-string file:///dev/stdin >/dev/null
}
if aws secretsmanager describe-secret --secret-id "$STACK/sign-in" >/dev/null 2>&1; then store_secret put-secret-value --secret-id "$STACK/sign-in"
else store_secret create-secret --name "$STACK/sign-in" --description "Secret of the Helixona dashboard's registration in the directory of accounts"; fi
echo "   secret stored"

# ---- 3. automatic deployment (only if asked for) ----
if [ "$AUTO" = "yes" ]; then
  say "Switching automatic deployment on"
  # The settings travel with the account, not with the repository: GitHub reads them from here at deploy time.
  grep -vE '^[[:space:]]*(#|$)' "$CONFIG" | sed -E 's/[[:space:]]+#.*$//' \
    | aws ssm put-parameter --name "/$STACK/config" --type String --overwrite --value file:///dev/stdin >/dev/null
  PROVIDER=$(aws iam list-open-id-connect-providers --query "OpenIDConnectProviderList[?ends_with(Arn, '/token.actions.githubusercontent.com')].Arn | [0]" --output text)
  [ "$PROVIDER" != "None" ] || PROVIDER=""
  # If this stack created the account's GitHub sign-in provider itself, it keeps it (naming it "existing" would delete it).
  if aws cloudformation describe-stack-resource --stack-name "$STACK-ci" --logical-resource-id GitHubProvider >/dev/null 2>&1; then PROVIDER=""; fi
  # GitHub identifies a run by the repository's name and by two permanent numbers: its owner's and its own.
  IDS=${GITHUB_REPOSITORY_IDS:-}          # "owner-number repository-number"; looked up from GitHub when not given
  [ -n "$IDS" ] || IDS=$(curl -fsS -m 20 -H "Accept: application/vnd.github+json" "https://api.github.com/repos/$REPOSITORY" 2>/dev/null \
                          | python3 -c 'import json,sys; r=json.load(sys.stdin); print(int(r["owner"]["id"]), int(r["id"]))' 2>/dev/null || true)
  [ -n "$IDS" ] || { [ "$REPOSITORY" != "crpozo/helixona-billing-dashboard" ] || IDS="28877839 1427690268"; }      # these never change
  if [ -z "$IDS" ]; then
    echo "   GitHub could not be asked for the numbers of $REPOSITORY (is it private?). Give them as GITHUB_REPOSITORY_IDS=\"<owner number> <repository number>\"."
    echo "   Automatic deployment was not switched on. The dashboard is deployed by hand below; nothing else is affected."
    AUTO=failed
  elif aws cloudformation deploy --stack-name "$STACK-ci" --template-file aws/ci-role.yaml --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset \
       --parameter-overrides "Repository=$REPOSITORY" "RepositoryOwnerId=${IDS%% *}" "RepositoryId=${IDS##* }" "DashboardStack=$STACK" "DirectoryPoolId=$S_POOL" "DirectoryRegion=$POOL_REGION" "ExistingProviderArn=$PROVIDER"; then
    ROLE="arn:aws:iam::$ACCOUNT:role/helixona-ci-dashboard-deploy"
  else
    echo "   Automatic deployment could not be switched on (reason above). The dashboard is deployed by hand below; nothing else is affected."
    AUTO=failed
  fi
fi

# ---- 4. deploy now ----
YES=1 bash aws/deploy.sh

if [ "$AUTO" = "yes" ]; then
  cat <<MSG

== One last step, in GitHub (once)
Open   https://github.com/$REPOSITORY/settings/variables/actions/new
  Name   AWS_DEPLOY_ROLE_ARN
  Value  $ROLE
and press "Add variable". From then on, changes pushed to the main branch are tested and deployed by themselves.
To switch automatic deployment off again:   aws cloudformation delete-stack --stack-name $STACK-ci
MSG
fi
