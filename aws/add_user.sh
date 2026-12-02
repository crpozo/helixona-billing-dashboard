#!/usr/bin/env bash
# Gives people access to the dashboard.
#     bash aws/add_user.sh person@helixona.com another@helixona.com
#     bash aws/add_user.sh --remove person@helixona.com
#     bash aws/add_user.sh --list
#
# One account for everything: people sign in with their Helixona AI Assistant account, and this script only adds
# them to the group that may open the dashboard. Someone who has no account yet gets one first, in the Assistant:
# ai.helixona.com > Administration > Users.
set -euo pipefail
cd "$(dirname "$0")/.."
CONFIG=${CONFIG:-aws/config.env}
[ -f "$CONFIG" ] && { set -a; . "$CONFIG"; set +a; }
export AWS_PAGER=""
POOL_NAME=${SHARED_POOL_NAME:-helixona-prod-users}
POOL_REGION=${SHARED_POOL_REGION:-us-east-1}
GROUPS_ALLOWED=${ALLOWED_GROUPS-dashboard}
GROUP=${GROUPS_ALLOWED%%,*}
ACTION=add
case "${1:-}" in --remove) ACTION=remove; shift;; --list) ACTION=list; shift;; esac
[ "$ACTION" = "list" ] || [ $# -gt 0 ] || { echo "Usage: bash aws/add_user.sh [--remove] person@helixona.com [more addresses]   |   bash aws/add_user.sh --list"; exit 1; }

cog() { aws cognito-idp --region "$POOL_REGION" "$@"; }
POOL=$(cog list-user-pools --max-results 60 --query "UserPools[?Name=='$POOL_NAME'].Id | [0]" --output text)
[ -n "$POOL" ] && [ "$POOL" != "None" ] || { echo "The directory of Helixona accounts \"$POOL_NAME\" is not in this AWS account."; exit 1; }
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
    echo "$email can no longer open the dashboard; an open session closes within ten minutes. Their Helixona account is otherwise unchanged."
  else
    cog admin-add-user-to-group --user-pool-id "$POOL" --username "$email" --group-name "$GROUP"
    echo "$email can now open the dashboard with their Helixona account."
  fi
done
