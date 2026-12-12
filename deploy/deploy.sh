#!/usr/bin/env bash
# Deploy Supplier iScan to Google Cloud Run (#52). Called by the GitHub workflows; also usable by hand.
#
#   deploy/deploy.sh ENV images     print the image references now running in ENV (dev), for promotion
#   deploy/deploy.sh ENV migrate    apply the database migrations (a Cloud Run job, run and awaited)
#   deploy/deploy.sh ENV deploy     deploy API and frontend (check /health, then send traffic), then the worker job
#   deploy/deploy.sh ENV health     check the API and the frontend of ENV
#   deploy/deploy.sh dev relay      deploy the alert relay (#53, dev only; IMAGE_RELAY by digest)
#
# ENV is dev or prod. Settings come from the environment (names only; the workflows read them from
# GitHub variables), never from a file with a secret:
#   GCP_PROJECT_ID, GCP_REGION                    where
#   IMAGE_API, IMAGE_WEB, IMAGE_COLLECTOR         images, pinned by digest (name@sha256:...)
#   CRAWLER_CONTACT_URL                           public contact page named in the crawler's User-Agent
#                                                 (https://<frontend address>/crawler, #238)
#   CRAWLER_CONTACT_EMAIL                         published contact address shown on that page (#238)
#   EUR_PER_USD                                   optional: EUR for 1 USD, for costs in EUR
#   FAULT_INJECTION_FAIL_RUNS                     optional, dev only: the alert drill switch (#53);
#                                                 prod refuses to deploy when it is set to anything
#                                                 but false, here or in deploy/env/prod.yaml
# Secrets are referenced by NAME from Secret Manager (iscan-ENV-<name>, see the owner guide); this
# script never reads a secret value. Sizing: deploy/env/ENV.conf; container settings: deploy/env/ENV.yaml.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
env_name="${1:-}"
action="${2:-}"
case "$env_name" in dev | prod) ;; *) echo "usage: deploy.sh dev|prod images|migrate|deploy|health|relay" >&2; exit 2 ;; esac

# The alert drill switch (#53) never reaches production: checked before anything else is done.
fault_switch_on() {
  local value="${FAULT_INJECTION_FAIL_RUNS:-}"
  value="$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
  if [ -n "$value" ] && [ "$value" != "false" ]; then return 0; fi
  # In the committed settings file: any value other than "false" counts as on.
  grep -E '^[[:space:]]*FAULT_INJECTION_FAIL_RUNS[[:space:]]*:' "$here/env/$env_name.yaml" \
    | grep -Eiv ':[[:space:]]*"?false"?[[:space:]]*(#.*)?$' > /dev/null
}
if [ "$env_name" = prod ] && fault_switch_on; then
  echo "Refused: FAULT_INJECTION_FAIL_RUNS is set for prod. The alert drill switch is for dev only." >&2
  exit 2
fi

need() { for name in "$@"; do [ -n "${!name:-}" ] || { echo "Missing setting: $name" >&2; exit 2; }; done; }
need GCP_PROJECT_ID GCP_REGION

# shellcheck disable=SC1090
source "$here/env/$env_name.conf"
runtime_sa="iscan-runtime@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
web_sa="iscan-web@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
api_service="iscan-api-$env_name"
web_service="iscan-web-$env_name"
# The hosted worker is a Cloud Run job (#200), started by the API when it queues work. The worker pool of
# the same name (before #200) is no longer deployed; deleting it is the owner's step (guide).
worker_job="iscan-worker-$env_name"
worker_pool="iscan-worker-$env_name"
migrate_job="iscan-migrate-$env_name"
gc=(gcloud --project "$GCP_PROJECT_ID" --quiet)
# GIT_SHA (set by the dev workflow) is recorded on the services, so that a promotion uses the scripts
# and settings of the commit that produced the images.
labels="app=iscan,env=$env_name${GIT_SHA:+,commit=$GIT_SHA}"

secret_exists() { "${gc[@]}" secrets describe "iscan-$env_name-$1" > /dev/null 2>&1; }

# The public addresses. Cloud Run gives every service a stable address built from the project number.
project_number() { "${gc[@]}" projects describe "$GCP_PROJECT_ID" --format='value(projectNumber)'; }
run_app_url() { echo "https://$1-$(project_number).$GCP_REGION.run.app"; }

service_json() { "${gc[@]}" run services describe "$1" --region "$GCP_REGION" --format=json; }

# GET /health must answer 200 with the API and the database available. Retries cover a cold start.
# Prints the names of the missing provider settings (names only), which are not a failure.
check_api() {
  local base="$1" attempt body
  for attempt in $(seq 1 20); do
    if body="$(curl --silent --fail --max-time 30 "$base/health")"; then
      if python3 -c '
import json, sys
health = json.loads(sys.argv[1])
if health.get("api") != "available" or health.get("database") != "available":
    sys.exit(1)
missing = health.get("missing_settings", [])
print("Health: api and database available" + ("; settings not set: " + ", ".join(missing) if missing else ""))
' "$body"; then
        return 0
      fi
    fi
    echo "Health check attempt $attempt did not pass; waiting"
    sleep 15
  done
  return 1
}

# Cloud Run records every request, with its full URL, in Cloud Logging (outside the application's control).
# The invitation token is part of the URL path, so those entries are excluded from the project's _Default
# log sink (the entries are not stored). Idempotent: created when missing, updated when present. Covers the
# web and API services of dev and prod, which share the project. Needs roles/logging.configWriter (guide).
ensure_log_exclusion() {
  local name="iscan-no-invitation-urls"
  local filter='resource.type="cloud_run_revision" AND log_id("run.googleapis.com/requests") AND httpRequest.requestUrl:"/invitations/"'
  local spec="name=$name,filter=$filter,description=Invitation tokens are part of the URL: do not store those request logs"
  if "${gc[@]}" logging sinks describe _Default --format=json | python3 -c '
import json, sys
sys.exit(0 if any(e.get("name") == sys.argv[1] for e in json.load(sys.stdin).get("exclusions", [])) else 1)
' "$name"; then
    "${gc[@]}" logging sinks update _Default --update-exclusion="$spec"
  else
    "${gc[@]}" logging sinks update _Default --add-exclusion="$spec"
  fi
}

case "$action" in
images)
  # Reads what is running, so that production gets exactly the images that were tested in dev.
  api_json="$(service_json "iscan-api-dev")"
  web_json="$(service_json "iscan-web-dev")"
  python3 - "$api_json" "$web_json" <<'PY'
import json
import re
import sys

api_service = json.loads(sys.argv[1])
web_service = json.loads(sys.argv[2])
api = api_service["spec"]["template"]["spec"]["containers"]
web = web_service["spec"]["template"]["spec"]["containers"]
by_name = {c["name"]: c["image"] for c in api}
images = {
    "IMAGE_API": by_name.get("api"),
    "IMAGE_COLLECTOR": by_name.get("collector"),
    "IMAGE_WEB": web[0]["image"],
}
for name, image in images.items():
    if not image or "@sha256:" not in image:
        sys.exit(f"{name} in dev is not pinned by digest: {image}")
    print(f"{name}={image}")
sha = api_service.get("metadata", {}).get("labels", {}).get("commit", "")
if not re.fullmatch(r"[0-9a-f]{40}", sha):
    sys.exit("the dev API service has no commit label: deploy to dev first")
print(f"GIT_SHA={sha}")
PY
  ;;

migrate)
  need IMAGE_API
  secret_exists database-url || { echo "Secret iscan-$env_name-database-url does not exist" >&2; exit 1; }
  "${gc[@]}" run jobs deploy "$migrate_job" --region "$GCP_REGION" --image "$IMAGE_API" \
    --service-account "$runtime_sa" --command /opt/venv/bin/python --args="-m,app.migrate" \
    --set-secrets "DATABASE_URL=iscan-$env_name-database-url:latest" \
    --cpu 1 --memory 1Gi --max-retries 0 --task-timeout 1800 --labels "$labels"
  "${gc[@]}" run jobs execute "$migrate_job" --region "$GCP_REGION" --wait
  ;;

deploy)
  need IMAGE_API IMAGE_WEB IMAGE_COLLECTOR CRAWLER_CONTACT_URL CRAWLER_CONTACT_EMAIL
  ensure_log_exclusion
  web_origin="$(run_app_url "$web_service")"
  # The browser talks to the frontend only; its nginx forwards /api/ to this address (frontend/deploy).
  api_url="$(run_app_url "$api_service")"
  work="$(mktemp -d)"
  trap 'rm -rf "$work"' EXIT

  # Container settings: the committed file, plus the values that differ by deployment.
  # Secrets that are files (private content) are mounted from Secret Manager; their paths are settings.
  cp "$here/env/$env_name.yaml" "$work/app.yaml"
  {
    echo "CRAWLER_CONTACT_URL: \"$CRAWLER_CONTACT_URL\""
    echo "CRAWLER_CONTACT_EMAIL: \"$CRAWLER_CONTACT_EMAIL\""
    echo "CORS_ALLOWED_ORIGINS: \"$web_origin\""
    # The conversion rate used for costs in EUR (needed when a USD-priced provider is selected).
    [ -z "${EUR_PER_USD:-}" ] || echo "EUR_PER_USD: \"$EUR_PER_USD\""
    # The environment the instance runs in: the application accepts the drill switch only in dev.
    echo "DEPLOYMENT_ENVIRONMENT: \"$env_name\""
  } >> "$work/app.yaml"

  # Secrets by name. Required ones must exist; the others are passed on when they exist.
  base_secrets="DATABASE_URL=iscan-$env_name-database-url:latest"
  api_secrets="$base_secrets,ADMIN_EMAIL=iscan-$env_name-admin-email:latest,ADMIN_PASSWORD=iscan-$env_name-admin-password:latest"
  for required in database-url admin-email admin-password; do
    secret_exists "$required" || { echo "Secret iscan-$env_name-$required does not exist" >&2; exit 1; }
  done
  extra=""
  for pair in ANTHROPIC_API_KEY:anthropic-api-key GEMINI_API_KEY:gemini-api-key OPENAI_API_KEY:openai-api-key \
    MISTRAL_API_KEY:mistral-api-key PERPLEXITY_API_KEY:perplexity-api-key; do
    if secret_exists "${pair#*:}"; then extra="$extra,${pair%%:*}=iscan-$env_name-${pair#*:}:latest"; fi
  done
  # Cloud Run worker pools cannot mount a secret as a file yet ("Secrets volume mount is not supported
  # for Worker Pools yet"), so the worker gets each content secret as an environment variable,
  # <NAME>_CONTENT, which the application writes to a private file at startup (app/config.py,
  # _content_file). The API and the migration job mount the same secrets as files. The worker job (#200)
  # keeps this form, unchanged from the worker pool.
  worker_extra="$extra"
  cp "$work/app.yaml" "$work/worker.yaml"
  for pair in PROVIDER_CONFIG_FILE:provider-config PRICE_TABLE_FILE:price-table PROFILE_DEFINITION_FILE:profile-definition \
    PROMPT_SET_FILE:prompt-set COUNTRY_TABLE_FILE:country-table PDF_DISCLAIMER_FILE:pdf-disclaimer \
    AUTHORITY_STATEMENT_FILE:authority-statement CRAWLER_CONTACT_TEXT_FILE:crawler-contact-text; do
    if secret_exists "${pair#*:}"; then
      mount="/secrets/${pair#*:}/content.json"
      extra="$extra,$mount=iscan-$env_name-${pair#*:}:latest"
      echo "${pair%%:*}: \"$mount\"" >> "$work/app.yaml"
      worker_extra="$worker_extra,${pair%%_FILE:*}_CONTENT=iscan-$env_name-${pair#*:}:latest"
    fi
  done
  # The API starts one execution of the worker job after each commit that queues work (#200).
  echo "WORKER_JOB_NAME: \"projects/$GCP_PROJECT_ID/locations/$GCP_REGION/jobs/$worker_job\"" >> "$work/app.yaml"

  # --- API (with the telemetry sidecar). The new revision gets no traffic until /health passes. ---
  # --no-traffic is not supported when creating a new service; skip it and the candidate tag on first deploy.
  if "${gc[@]}" run services describe "$api_service" --region "$GCP_REGION" > /dev/null 2>&1; then
    _api_traffic_flags=(--no-traffic --tag candidate)
  else
    _api_traffic_flags=()
  fi
  "${gc[@]}" run deploy "$api_service" --region "$GCP_REGION" \
    --service-account "$runtime_sa" --allow-unauthenticated \
    --min-instances "$API_MIN_INSTANCES" --max-instances "$API_MAX_INSTANCES" \
    --concurrency "$API_CONCURRENCY" --timeout "$API_TIMEOUT_SECONDS" --cpu-boost \
    "${_api_traffic_flags[@]}" --labels "$labels" \
    --container api --image "$IMAGE_API" --port 8000 --cpu "$API_CPU" --memory "$API_MEMORY" \
    --env-vars-file "$work/app.yaml" --set-secrets "$api_secrets$extra" \
    --container collector --image "$IMAGE_COLLECTOR" --cpu "$COLLECTOR_CPU" --memory "$COLLECTOR_MEMORY"

  if [ "${#_api_traffic_flags[@]}" -gt 0 ]; then
    candidate="$(service_json "$api_service" | python3 -c '
import json, sys
for t in json.load(sys.stdin).get("status", {}).get("traffic", []):
    if t.get("tag") == "candidate":
        print(t["url"])
')"
    [ -n "$candidate" ] || { echo "The candidate revision has no address" >&2; exit 1; }
    check_api "$candidate" || { echo "The new API revision failed its health check; traffic was not moved." >&2; exit 1; }
    "${gc[@]}" run services update-traffic "$api_service" --region "$GCP_REGION" --to-latest --remove-tags candidate
  else
    check_api "$(run_app_url "$api_service")" || { echo "The new API revision failed its health check." >&2; exit 1; }
  fi

  # --- Frontend. One image for every environment; the API address is set here, at run time. ---
  "${gc[@]}" run deploy "$web_service" --region "$GCP_REGION" \
    --image "$IMAGE_WEB" --port 8080 --service-account "$web_sa" --allow-unauthenticated \
    --cpu "$WEB_CPU" --memory "$WEB_MEMORY" --min-instances 0 --max-instances "$WEB_MAX_INSTANCES" \
    --set-env-vars "API_UPSTREAM_URL=$api_url" --labels "$labels"

  # --- Worker: a Cloud Run job (#200), after the API passed its health check. ---
  # Same image, service account, environment, secrets and telemetry sidecar as the worker pool had. Drain
  # mode: an execution processes the queue and exits once it stayed empty for one poll interval. One task,
  # no retry (a crashed execution's job is taken again by the next execution, after its lease), and the
  # task timeout caps any single execution. The deploy never executes the job: on the very first deploy, a
  # run queued before the job exists waits for the next start (the API logs a warning).
  # Content secrets are passed as <NAME>_CONTENT environment variables, as for the worker pool.
  "${gc[@]}" run jobs deploy "$worker_job" --region "$GCP_REGION" \
    --service-account "$runtime_sa" --tasks 1 --max-retries 0 --task-timeout 3600 --labels "$labels" \
    --container worker --image "$IMAGE_API" --command /opt/venv/bin/python --args="-m,app.worker,--until-empty" \
    --cpu "$WORKER_CPU" --memory "$WORKER_MEMORY" \
    --env-vars-file "$work/worker.yaml" --set-secrets "$base_secrets$worker_extra" \
    --container collector --image "$IMAGE_COLLECTOR" --cpu "$COLLECTOR_CPU" --memory "$COLLECTOR_MEMORY"
  # The runtime service account may start this job, and only this one (no project-level role).
  "${gc[@]}" run jobs add-iam-policy-binding "$worker_job" --region "$GCP_REGION" \
    --member "serviceAccount:$runtime_sa" --role roles/run.invoker > /dev/null
  # The worker pool of before #200, if it still exists, is kept at zero instances (the owner deletes it).
  if "${gc[@]}" beta run worker-pools describe "$worker_pool" --region "$GCP_REGION" > /dev/null 2>&1; then
    "${gc[@]}" beta run worker-pools update "$worker_pool" --region "$GCP_REGION" --instances 0
  fi
  ;;

health)
  check_api "$(service_json "$api_service" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"]["url"])')"
  web="$(service_json "$web_service" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"]["url"])')"
  curl --silent --show-error --fail --max-time 30 "$web/" > /dev/null
  echo "Frontend answers at $web"
  ;;

relay)
  # The alert relay (#53): Cloud Monitoring webhook in, GitHub workflow_dispatch out. Dev only.
  # Public address (a Cloud Monitoring webhook cannot sign in to Google), protected by the channel's
  # basic-auth password. Its own service account reads only its two secrets (runbook). One instance.
  [ "$env_name" = dev ] || { echo "The alert relay is deployed in dev only (#53)" >&2; exit 2; }
  need IMAGE_RELAY GITHUB_REPOSITORY
  case "$IMAGE_RELAY" in *@sha256:*) ;; *) echo "IMAGE_RELAY must be pinned by digest" >&2; exit 2 ;; esac
  for required in alert-webhook-token github-dispatch-token; do
    secret_exists "$required" || { echo "Secret iscan-$env_name-$required does not exist" >&2; exit 1; }
  done
  "${gc[@]}" run deploy iscan-alert-relay --region "$GCP_REGION" --image "$IMAGE_RELAY" \
    --service-account "iscan-alert-relay@${GCP_PROJECT_ID}.iam.gserviceaccount.com" \
    --allow-unauthenticated --min-instances 0 --max-instances 1 --concurrency 4 \
    --cpu 1 --memory 256Mi --timeout 30 --labels "$labels" \
    --set-env-vars "GITHUB_REPOSITORY=$GITHUB_REPOSITORY,ONCALL_ENVIRONMENT=$env_name" \
    --set-secrets "WEBHOOK_PASSWORD=iscan-$env_name-alert-webhook-token:latest,GITHUB_DISPATCH_TOKEN=iscan-$env_name-github-dispatch-token:latest"
  echo "Relay address (URL of the webhook channel): $(run_app_url iscan-alert-relay)/"
  ;;

*)
  echo "usage: deploy.sh dev|prod images|migrate|deploy|health|relay" >&2
  exit 2
  ;;
esac
