# StockSender on Google Cloud

The current dashboard runs as a private Cloud Run web service. Two Cloud Scheduler jobs call it every day at 9 a.m. and 2:30 p.m. America/Chicago. The afternoon slot is before the regular U.S. equities close, except on early-close days. The schedule still runs on weekends and holidays. GitHub is optional; deploy these files directly. This bundle has no API keys and does not send standalone price alerts.

## Local check

Use Python 3.12:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
```

The tests use mock stock data, mail and Firestore. They do not send anything.

## Start with dry runs

Use an existing Google Cloud project with billing enabled. Run the commands from this directory with a signed-in Google Cloud CLI and permission to set up the project. Choose a project and region before running:

```sh
PROJECT=your-project-id
REGION=us-central1
SERVICE=stocksender-dashboard
JOB=stocksender-dashboard
RUNTIME=stocksender-runtime@$PROJECT.iam.gserviceaccount.com
SCHEDULER=stocksender-scheduler@$PROJECT.iam.gserviceaccount.com

gcloud config set project "$PROJECT"
gcloud services enable run.googleapis.com cloudscheduler.googleapis.com \
  firestore.googleapis.com secretmanager.googleapis.com cloudbuild.googleapis.com \
  artifactregistry.googleapis.com

gcloud iam service-accounts create stocksender-runtime
gcloud iam service-accounts create stocksender-scheduler

# Create only if this project does not already have a default Firestore database.
gcloud firestore databases create --database='(default)' \
  --location="$REGION" --type=firestore-native
gcloud projects add-iam-policy-binding "$PROJECT" \
  --member="serviceAccount:$RUNTIME" --role=roles/datastore.user
```

Follow the Cloud Run source-deployment permission guidance if your deployer or Cloud Build account needs authorization. The deployer also needs permission to attach the runtime and Scheduler service accounts. The Scheduler service agent should retain its default Cloud Scheduler Service Agent role.

In **Secret Manager**, create the following secrets and grant only the runtime service account **Secret Manager Secret Accessor** on each secret. Use new keys for any that were committed publicly. Never put their values in Git, chat, or the command line.

- Required to build a report: `FINNHUB_API_KEY`.
- Optional: `NEWS_API_KEY` for company news and `ANTHROPIC_API_KEY` for AI commentary.
- Required for live sending: `EMAIL_ADDRESS`, `EMAIL_PASSWORD` (Gmail app password), and `TO_EMAIL`.

Deploy without email credentials first. Add optional secrets to the comma-separated `--set-secrets` list only if created:

```sh
gcloud run deploy "$SERVICE" --source . --region="$REGION" \
  --service-account="$RUNTIME" --no-allow-unauthenticated \
  --timeout=590s --concurrency=1 --max-instances=2 \
  --set-env-vars=DASHBOARD_SEND_ENABLED=false \
  --set-secrets=FINNHUB_API_KEY=FINNHUB_API_KEY:latest

URL="$(gcloud run services describe "$SERVICE" --region="$REGION" --format='value(status.url)')"
gcloud run services add-iam-policy-binding "$SERVICE" --region="$REGION" \
  --member="serviceAccount:$SCHEDULER" --role=roles/run.invoker
for SLOT in morning afternoon; do
  NAME="$JOB"; CRON="0 9 * * *"
  if [ "$SLOT" = afternoon ]; then NAME="$JOB-afternoon"; CRON="30 14 * * *"; fi
  ACTION=create
  if gcloud scheduler jobs describe "$NAME" --location="$REGION" >/dev/null 2>&1; then ACTION=update; fi
  gcloud scheduler jobs "$ACTION" http "$NAME" --location="$REGION" \
    --schedule="$CRON" --time-zone=America/Chicago \
    --uri="$URL/send-dashboard" --http-method=POST \
    --oidc-service-account-email="$SCHEDULER" --oidc-token-audience="$URL" \
    --attempt-deadline=600s --max-retry-attempts=1 --max-retry-duration=120s
done
```

Let both slots run over at least two days. In Cloud Run logs, compare the ages at `started` and `dry_run_ready`; the difference is report generation time. Check the corresponding Cloud Scheduler logs if no request arrives. A manual “Run now” outside the exact scheduled slot is not a valid timing test.

## Update an existing dry-run deployment

From a fresh checkout of this branch, run `bash scripts/update-dry-run-schedule.sh YOUR_PROJECT_ID`. It verifies that email is disabled, deploys the revised time check, changes the old Scheduler job to morning-only, and creates a separate afternoon job. Do not use this script on a live email deployment.

## Cut over only after checking timing

1. In the old GitHub repo's Actions tab, disable **Price Alerts** and **Daily Market Email** and check for any runs already in progress. If another host runs StockSender, disable its schedule too. Do **not** merge this branch just to deploy it. The legacy GitHub dashboard workflow would need the external API secrets wired in before it could serve as a fallback from these files.
2. Add the three mail secrets to Cloud Run, leaving optional secrets as configured:

```sh
gcloud run services update "$SERVICE" --region="$REGION" \
  --update-secrets=EMAIL_ADDRESS=EMAIL_ADDRESS:latest,EMAIL_PASSWORD=EMAIL_PASSWORD:latest,TO_EMAIL=TO_EMAIL:latest \
  --update-env-vars=DASHBOARD_SEND_ENABLED=true
```

3. Confirm `smtp_accepted` and check one actual email for each slot. The log confirms Gmail accepted the send, not that it reached the inbox at a specific second. To pause all sending, use the same service update with `DASHBOARD_SEND_ENABLED=false`.

The handler uses the **original** Scheduler timestamp, not the time a retry runs. After ten minutes it will not start sending, even if report generation finishes late. A Firestore record claims each Chicago date and slot before sending, so retried requests do not send duplicates. An uncertain SMTP error is logged and not retried; this deliberately favors a missed report over a possible duplicate. A Google Cloud billing account is required and additional services can incur usage charges.

References: [private scheduled Cloud Run services](https://docs.cloud.google.com/run/docs/triggering/using-scheduler), [Scheduler deduplication](https://docs.cloud.google.com/scheduler/docs/configuring/deduplicate-job-requests), [Cloud Run source deployment](https://docs.cloud.google.com/run/docs/deploying-source-code), [Cloud Run secrets](https://docs.cloud.google.com/run/docs/configuring/services/secrets).
