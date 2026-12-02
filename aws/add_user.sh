#!/usr/bin/env bash
# Gives people access to the dashboard.
#     bash aws/add_user.sh person@helixona.com another@helixona.com
#     bash aws/add_user.sh --remove person@helixona.com
#     bash aws/add_user.sh --list                 who may open the dashboard
#     bash aws/add_user.sh --accounts             every Helixona account that exists (to find the right address)
#     bash aws/add_user.sh --create "Full Name" person@helixona.com [staff|admin]
#                                                 a NEW Helixona account, made the way the Assistant's Administration
#                                                 page makes one (invitation e-mail with a temporary password), and
#                                                 access to the dashboard in the same step. The role is the person's
#                                                 role in the Assistant: staff (the default) or admin, who also manages
#                                                 its users. For an account that already exists it only sets the role.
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
case "${1:-}" in --remove) ACTION=remove; shift;; --list) ACTION=list; shift;; --accounts) ACTION=accounts; shift;; --create) ACTION=create; shift;; esac
[ "$ACTION" = "list" ] || [ "$ACTION" = "accounts" ] || [ "$ACTION" = "create" ] || [ $# -gt 0 ] || { echo "Usage: bash aws/add_user.sh [--remove] person@helixona.com [more addresses]   |   bash aws/add_user.sh --list   |   bash aws/add_user.sh --accounts"; exit 1; }

cog() { aws cognito-idp --region "$POOL_REGION" "$@"; }
POOL=$(cog list-user-pools --max-results 60 --query "UserPools[?Name=='$POOL_NAME'].Id | [0]" --output text)
[ -n "$POOL" ] && [ "$POOL" != "None" ] || { echo "The directory of Helixona accounts \"$POOL_NAME\" is not in this AWS account."; exit 1; }
if [ "$ACTION" = "accounts" ]; then
  echo "Helixona accounts (the ones people use for the Assistant). CONFIRMED = has signed in; FORCE_CHANGE_PASSWORD = invited, not signed in yet:"
  cog list-users --user-pool-id "$POOL" --query 'Users[].[Attributes[?Name==`email`].Value | [0], UserStatus, Enabled]' --output text \
    | awk '{ printf "   %-40s %s%s\n", $1, $2, ($3 == "False" ? "  (disabled)" : "") }' | sort
  exit 0
fi
if [ "$ACTION" = "create" ]; then
  role=${3:-staff}
  { [ $# -ge 2 ] && [ $# -le 3 ] && [[ "$2" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[^@[:space:]]+$ ]] && [[ ! "$1" =~ @ ]] && [[ "$role" =~ ^(staff|admin)$ ]]; } \
    || { echo 'Usage: bash aws/add_user.sh --create "Full Name" person@helixona.com [staff|admin]'; exit 1; }
  name=$1; email=$(tr '[:upper:]' '[:lower:]' <<<"$2")
  if cog admin-get-user --user-pool-id "$POOL" --username "$email" >/dev/null 2>&1; then
    echo "$email already has a Helixona account; no new one was created."
  else
    cog admin-create-user --user-pool-id "$POOL" --username "$email" --desired-delivery-mediums EMAIL \
      --user-attributes "Name=email,Value=$email" Name=email_verified,Value=true "Name=name,Value=$name" --query User.UserStatus --output text >/dev/null
    echo "Created the Helixona account $email ($name). The invitation with a temporary password is on its way to that address."
  fi
  # the Assistant's own rule: everyone is in "staff"; an administrator is in "admin" as well
  cog admin-add-user-to-group --user-pool-id "$POOL" --username "$email" --group-name staff
  if [ "$role" = "admin" ]; then
    cog admin-add-user-to-group --user-pool-id "$POOL" --username "$email" --group-name admin
    echo "   Role in the Assistant (ai.helixona.com): admin. It can manage the Assistant's users and see its audit and usage."
  else
    echo "   Role in the Assistant (ai.helixona.com): staff."
  fi
  [ -z "$GROUP" ] || { cog admin-add-user-to-group --user-pool-id "$POOL" --username "$email" --group-name "$GROUP"; echo "$email can now open the dashboard."; }
  echo "   First sign-in: the temporary password, then a new password, then the authenticator setup (QR code)."
  exit 0
fi
[ -n "$GROUP" ] || { echo "ALLOWED_GROUPS is empty: everyone with a Helixona account can already open the dashboard."; exit 0; }
if [ "$ACTION" = "list" ]; then
  echo "May open the dashboard (group \"$GROUP\"):"
  cog list-users-in-group --user-pool-id "$POOL" --group-name "$GROUP" --query 'Users[].Attributes[?Name==`email`].Value | []' --output text | tr '\t' '\n' | sed 's/^/   /'
  exit 0
fi
for email in "$@"; do
  if ! found=$(cog admin-get-user --user-pool-id "$POOL" --username "$email" 2>&1 >/dev/null); then
    if grep -q "UserNotFoundException" <<<"$found"; then
      echo "There is no Helixona account with the address $email."
      echo "   The address has to be exactly the one the person types to sign in to ai.helixona.com."
      start=${email%%@*}; start=${start:0:3}
      similar=$(cog list-users --user-pool-id "$POOL" --filter "email ^= \"$start\"" --query 'Users[].Attributes[?Name==`email`].Value | []' --output text 2>/dev/null | tr '\t' ' ')
      [ -n "$similar" ] && [ "$similar" != "None" ] && echo "   Accounts that start the same way: $similar"
      echo "   All accounts:  bash aws/add_user.sh --accounts     New account: ai.helixona.com > Administration > Users"
    else
      echo "Could not look up $email. What AWS answered: $(tail -1 <<<"$found" | cut -c1-200)"
    fi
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
