#!/usr/bin/env bash
# Gives people access to the dashboard. Each one receives an e-mail with a temporary password.
#     bash aws/add_user.sh person@helixona.com another@helixona.com
# To take access away:
#     aws cognito-idp admin-disable-user --user-pool-id <pool> --username person@helixona.com
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f aws/config.env ] && { set -a; . aws/config.env; set +a; }
STACK=${STACK:-helixona-dashboard}
export AWS_DEFAULT_REGION=${REGION:-us-west-2} AWS_PAGER=""
[ $# -gt 0 ] || { echo "Usage: bash aws/add_user.sh person@helixona.com [more addresses]"; exit 1; }
POOL=$(aws cloudformation describe-stacks --stack-name "$STACK" --query "Stacks[0].Outputs[?OutputKey=='UserPoolId'].OutputValue" --output text)
for email in "$@"; do
  aws cognito-idp admin-create-user --user-pool-id "$POOL" --username "$email" \
    --user-attributes "Name=email,Value=$email" Name=email_verified,Value=true \
    --desired-delivery-mediums EMAIL --query 'User.UserStatus' --output text >/dev/null
  echo "Invited $email"
done
