#!/usr/bin/env bash
# Publishes frontend/ to AWS Amplify Hosting and prints a public HTTPS link.
# Needs: aws CLI (logged in), zip, curl.   Usage:  bash scripts/deploy_frontend.sh
# Safe to re-run: it reuses the Amplify app and just uploads a new version.
set -euo pipefail
export AWS_PAGER=""
STACK="${STACK:-railSarthi}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-ap-southeast-2}}"
APP_NAME="${APP_NAME:-railsarthi-web}"
BRANCH="${BRANCH:-main}"

API=$(aws cloudformation describe-stacks --stack-name "$STACK" --region "$REGION" \
      --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text)
if [ -z "$API" ] || [ "$API" = "None" ]; then echo "Could not read ApiUrl from stack $STACK in $REGION"; exit 1; fi
echo "API: $API"

HERE="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$(mktemp -d)"; ZIP="$BUILD.zip"
cp -R "$HERE/frontend/." "$BUILD/"
printf 'window.RAILSARTHI_API = "%s";\n' "$API" > "$BUILD/config.js"   # real API URL baked into the site
(cd "$BUILD" && zip -qr "$ZIP" .)

APP_ID=$(aws amplify list-apps --region "$REGION" --query "apps[?name=='$APP_NAME'].appId | [0]" --output text)
if [ -z "$APP_ID" ] || [ "$APP_ID" = "None" ]; then
  APP_ID=$(aws amplify create-app --name "$APP_NAME" --region "$REGION" --query app.appId --output text)
  aws amplify create-branch --app-id "$APP_ID" --branch-name "$BRANCH" --region "$REGION" >/dev/null
  echo "Created Amplify app $APP_ID"
fi

read -r JOB UPLOAD_URL < <(aws amplify create-deployment --app-id "$APP_ID" --branch-name "$BRANCH" --region "$REGION" \
                           --query '[jobId,zipUploadUrl]' --output text)
curl -sS --fail -T "$ZIP" "$UPLOAD_URL"
aws amplify start-deployment --app-id "$APP_ID" --branch-name "$BRANCH" --job-id "$JOB" --region "$REGION" >/dev/null

for _ in $(seq 1 40); do
  STATUS=$(aws amplify get-job --app-id "$APP_ID" --branch-name "$BRANCH" --job-id "$JOB" --region "$REGION" \
           --query job.summary.status --output text)
  echo "deployment: $STATUS"
  [ "$STATUS" = "SUCCEED" ] && break
  [ "$STATUS" = "FAILED" ] && { echo "Deployment failed. Use the console method in docs/DEPLOY_LIVE.md"; exit 1; }
  sleep 5
done
DOMAIN=$(aws amplify get-app --app-id "$APP_ID" --region "$REGION" --query app.defaultDomain --output text)
echo
echo "LIVE URL: https://$BRANCH.$DOMAIN"
echo "Next: sam deploy --parameter-overrides AppUrl=https://$BRANCH.$DOMAIN AllowedOrigin=https://$BRANCH.$DOMAIN"
