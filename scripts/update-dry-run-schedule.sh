#!/usr/bin/env bash
# Update an existing StockSender dry-run deployment; do not use for live email.
set -euo pipefail

project="$1"
region=us-central1
service=stocksender-dashboard
source_dir="$(cd "$(dirname "$0")/.." && pwd)"
scheduler="stocksender-scheduler@$project.iam.gserviceaccount.com"

if ! gcloud run services describe "$service" --project="$project" --region="$region" --format=json |
  python3 -c 'import json,sys; c=json.load(sys.stdin)["spec"]["template"]["spec"]["containers"][0]; sys.exit(not any(e["name"] == "DASHBOARD_SEND_ENABLED" and e.get("value") == "false" for e in c.get("env", [])))'
then
  echo "Stopped: could not verify that the existing service is in dry-run mode." >&2
  exit 1
fi

gcloud run deploy "$service" --project="$project" --region="$region" \
  --source="$source_dir" --no-allow-unauthenticated --update-env-vars=DASHBOARD_SEND_ENABLED=false --quiet

url="$(gcloud run services describe "$service" --project="$project" --region="$region" --format='value(status.url)')"
for slot in afternoon morning; do
  name="$service"; cron='0 9 * * *'
  if [[ "$slot" == afternoon ]]; then name="$service-afternoon"; cron='30 14 * * *'; fi
  action=create
  if gcloud scheduler jobs describe "$name" --project="$project" --location="$region" >/dev/null 2>&1; then
    action=update
  fi
  gcloud scheduler jobs "$action" http "$name" --project="$project" --location="$region" \
    --schedule="$cron" --time-zone=America/Chicago \
    --uri="$url/send-dashboard" --http-method=POST \
    --oidc-service-account-email="$scheduler" --oidc-token-audience="$url" \
    --attempt-deadline=600s --max-retry-attempts=1 --max-retry-duration=120s
  gcloud scheduler jobs describe "$name" --project="$project" --location="$region" \
    --format='yaml(name,state,schedule,timeZone,scheduleTime)'
done
