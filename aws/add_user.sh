#!/usr/bin/env bash
# Gives people access to the dashboard.
#     bash aws/add_user.sh person@helixona.com another@helixona.com
#     bash aws/add_user.sh --remove person@helixona.com
#     bash aws/add_user.sh --list
#
# One account for everything (the default): people sign in with their Helixona AI Assistant account, and this
# script only adds them to the group that may open the dashboard. Someone who has no Assistant account yet gets
# one first, in the Assistant: ai.helixona.com > Administration > Users.
#
# With accounts of its own (SHARED_POOL_NAME= empty in the config) each person receives an e-mail with a
# temporary password instead.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=${CONFIG:-aws/config.env}
[ -f "$CONFIG" ] && { set -a; . "$CONFIG"; set +a; }
STACK=${STACK:-helixona-dashboard}
export AWS_DEFAULT_REGION=${REGION:-us-west-2} AWS_PAGER=""
POOL_NAME=${SHARED_POOL_NAME-helixona-prod-users}
POOL_REGION=${SHARED_POOL_REGION:-us-east-1}
GROUPS_ALLOWED=${ALLOWED_GROUPS-dashboard}
GROUP=${GROUPS_ALLOWED%%,*}
ACTION=add
case "${1:-}" in --remove) ACTION=remove; shift;; --list) ACTION=list; shift;; esac
[ "$ACTION" = "list" ] || [ $# -gt 0 ] || { echo "Usage: bash aws/add_user.sh [--remove] person@helixona.com [more addresses]   |   bash aws/add_user.sh --list"; exit 1; }

if [ -n "$POOL_NAME" ]; then
  cog() { aws cognito-idp --region "$POOL_REGION" "$@"; }
  POOL=$(cog list-user-pools --max-results 60 --query "UserPools[?Name=='$POOL_NAME'].Id | [0]" --output text)
  [ -n "$POOL" ] && [ "$POOL" != "None" ] || { echo "The sign-in directory \"$POOL_NAME\" is not in this AWS account."; exit 1; }
  [ -n "$GROUP" ] || { echo "ALLOWED_GROUPS is empty: everyone with a Helixona account can already open the dashboard."; exit 0; }
  if [ "$ACTION" = "list" ]; then
    echo "May open the dashboard (group \"$GROUP\"):"
    cog list-users-in-group --user-pool-id "$POOL" --group-name "$GROUP" --query 'Users[].Attributes[?Name==`email`].Value | []' --output text | tr '\t' '\n' | sed 's/^/   /'
    exit 0
  fi
  for email in "$@"; do
    if ! cog admin-get-user --user-pool-id "$POOL" --username "$email" >/dev/null 2>&1; then
      echo "$email has no Helixona account yet. Create it in the Assistant (ai.helixona.com > Administration > Users), then run this again."
      continue
    fi
    if [ "$ACTION" = "remove" ]; then
      cog admin-remove-user-from-group --user-pool-id "$POOL" --username "$email" --group-name "$GROUP"
      echo "$email can no longer open the dashboard (their Helixona account is otherwise unchanged)."
    else
      cog admin-add-user-to-group --user-pool-id "$POOL" --username "$email" --group-name "$GROUP"
      echo "$email can open the dashboard with their Helixona account (if they are signed in right now, after signing out and in again)."
    fi
  done
else
  POOL=$(aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue" --output text)
  if [ "$ACTION" = "list" ]; then aws cognito-idp list-users --user-pool-id "$POOL" --query 'Users[].[Username,UserStatus,Enabled]' --output text; exit 0; fi
  for email in "$@"; do
    if [ "$ACTION" = "remove" ]; then
      aws cognito-idp admin-disable-user --user-pool-id "$POOL" --username "$email"; echo "Disabled $email"
    else
      aws cognito-idp admin-create-user --user-pool-id "$POOL" --username "$email" \
        --user-attributes "Name=email,Value=$email" Name=email_verified,Value=true \
        --desired-delivery-mediums EMAIL --query 'User.UserStatus' --output text >/dev/null
      echo "Invited $email"
    fi
  done
fi
