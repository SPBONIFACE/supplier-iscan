# Guide: running, testing, observing and deploying

The detail behind the [README](../README.md): how to run Supplier iScan locally, how it is tested, how it is observed
and how it is deployed. [Run it](#running-it) · [Test it](#testing) · [Observe it](#observability) ·
[Deploy it](#deployment)

## Running it

### Prerequisites

| Tool | Version | Pinned in |
| :--- | :--- | :--- |
| Docker with Compose v2 | any recent | |
| GNU Make | any | |
| uv | 0.12.24 | `backend/pyproject.toml` (`required-version`) |
| Python | 3.13.16 (uv downloads it if it is missing) | `backend/.python-version` |
| Node.js, with Corepack | 24.22.1 | `frontend/.node-version`, `frontend/.nvmrc`, `engines` in `frontend/package.json` |
| pnpm | 11.28.5 (Corepack installs it: `corepack enable pnpm`) | `packageManager` in `frontend/package.json` |

`make install` stops with an error if the uv or Node.js version differs from the pinned one.

### Configuration

```sh
cp .env.example .env
```

This step is optional. `.env.example` lists the secret names (database URL and password, the first administrator's
credentials, LLM provider API keys) with empty values. Fill in your own values in `.env`, which is never committed.
Without a `.env` file and without any provider key, the system starts with local defaults. Those defaults, for the
database and for the administrator, are for local use only.

On first start (empty database), the API creates the local administrator from `ADMIN_EMAIL` and `ADMIN_PASSWORD`.
For `make run`, `docker-compose.yml` provides local-only defaults: email `admin@localhost`, password
`local-only-admin-change-me`. To use your own, set both in `.env` or in the environment before the first start, for
example `ADMIN_EMAIL=you@example.com ADMIN_PASSWORD='…' make run`. They are read on first start only: changing them
afterwards changes nothing unless you start from an empty database (`docker compose down -v` deletes the local
data). Outside Docker Compose the application has no default and refuses to start without both.

Every run has a cost budget, `RUN_BUDGET_EUR` (EUR, above 0, at most 100000; the application has no default and
refuses to start without it). A run that reaches it ends `partial`, keeps what it produced and says which sections
were not covered. `make run` sets it to 5 through `docker-compose.yml` for local use; set your own in `.env` or the
environment.

Collection of public evidence is on in every run. Its worker needs `CRAWLER_CONTACT_URL` (`make run` uses a local
placeholder), the public page named in
the User-Agent of every request to a supplier's site; without it a run fails at collection. Every outbound request of
a run is capped (`COLLECT_MAX_REQUESTS`, default 200, permission checks included) as are the distinct websites
contacted (`COLLECT_MAX_DOMAINS`, default 25).

Extraction fills the `fact` fields of the profile from the stored sources and keeps a value only when its quote is
found in the cited source. It sends at most `EXTRACT_MAX_INPUT_CHARS` characters of source text per call (default
20000), and gives a certification fact the link of `IAF_CERTSEARCH_URL` (default `https://www.iafcertsearch.org/`).

### Commands

| Command | What it does |
| :--- | :--- |
| `make install` | Installs the backend and frontend dependencies from the lockfiles (`uv.lock`, `pnpm-lock.yaml`), without changing them, and fetches the name-detection model (below) |
| `make fetch-model` | Fetches the name-detection model used by redaction: about 1.2 GB, pinned revision, sha256-checked, into `~/.cache/supplier-iscan` (outside the repository; override with `REDACTION_MODEL_DIR`). Files already there are kept; nothing is downloaded at run time |
| `make eval CONFIG=<id> PROMPTS=<path>` | Evaluates the LLM features against the reference sets in `eval/` and writes a Markdown and JSON report to `eval/reports/` (not committed). `CONFIG=fake` replays recorded answers: plumbing only, no key, no network. A live run needs the key of the configuration, by name, and stays local. A reviewer rating file (`RATINGS=`, template `eval/reviewer_ratings.template.csv`) gives the "judged useful" metric; without it the report says "not rated" |
| `make provider-shape CONFIG=<id>` | One live retrieval call on a synthetic public query; writes the response shape (names and types only) to `diagnostics/` (git-ignored). See Configuration |
| `make provider-check CONFIG=<id>` | One tiny live structured call on a synthetic prompt; prints OK or the provider's error type and message. See Configuration |
| `make test-model` | The tests that use the real model (slow; `make test` leaves them out and uses a small fake detector) |
| `make lint` | Linters, format checks and type checks (Ruff and mypy; Biome and TypeScript) |
| `make test` | Backend and frontend tests, including the API contract test against `openapi.yaml` |
| `make run` | Starts the database, the API and the frontend with Docker Compose (`make stop` stops them) |

### Local URLs

| Service | URL |
| :--- | :--- |
| Frontend | http://localhost:5173 |
| API | http://localhost:8000 (port 8000, fixed in `docker-compose.yml`); health check: http://localhost:8000/health |
| Database | `127.0.0.1:5432`, reachable from this machine only |

Locally, use Chrome, Firefox or Edge: the session cookie is marked `Secure`, which Safari refuses on plain `http://localhost` (you would stay signed out although the password is accepted). The hosted instance uses HTTPS and works in every browser. Every port is published on `127.0.0.1` only. The API accepts browser requests from the origin set in
`CORS_ALLOWED_ORIGINS` (default `http://localhost:5173`). The API contract is [`openapi.yaml`](../openapi.yaml).

### In a browser (GitHub Codespaces)

For a machine where Docker or the toolchain cannot be installed. The dev container in `.devcontainer/` provides
Python 3.13.16 with uv, Node.js 24.22.1 with pnpm (through Corepack), Docker and a PostgreSQL 16 database for the
tests. Nothing to install by hand.

1. On the repository page on GitHub: **Code** > **Codespaces** > **Create codespace on main**. The first creation
   takes a few minutes; it ends by running `make install`.
2. In the codespace terminal, the same commands as on a laptop: `make lint`, `make test`, `make run`. The database
   used by the tests starts with the codespace; after `make stop`, start it again with
   `docker compose up -d --wait db`. To check it: `docker compose exec db psql -U supplier_iscan -c 'select version()'`.
3. After `make run`, open the **Ports** tab and open the forwarded address of port **5173** (Frontend). Port 8000
   is the API (`/health`). The database port is not forwarded. Forwarded ports are private to the account that
   opened the codespace: keep them private.

The API accepts browser requests from the codespace's own frontend address and from `http://localhost:5173`:
`devcontainer.json` sets `CORS_ALLOWED_ORIGINS` to these two origins, no wildcard. The database and administrator
credentials are the local-only defaults of `docker-compose.yml`.

No key is needed to install, lint, test or run. To use an LLM provider, add its key as a Codespaces secret under
the same name as in `.env.example` (for example `ANTHROPIC_API_KEY`): GitHub **Settings** > **Codespaces** >
**Secrets** > **New secret**, select this repository, then restart the codespace. Do not create a `.env` file in
the codespace.

Codespaces usage counts against the free monthly allowance (core hours and storage) of the GitHub account that opens
the codespace; stop or delete the codespace when you are done.

## Testing

`make test` runs everything; CI runs the same command, with `make lint`, on every pull request.

- **Backend unit tests** (pytest): parsing, validation, redaction rules, the quote check, budgets, wording rules.
- **Backend integration tests**, against a real PostgreSQL: the API routes through FastAPI's test client, the job
  queue and the worker stages with recorded provider answers, organisation isolation (one organisation never sees
  another's data), access rules for every route, migrations.
- **API contract test**: every route and response checked against [`openapi.yaml`](../openapi.yaml).
- **Frontend tests** (Vitest and Testing Library): every screen, its states and both languages.
- **LLM evaluation** (`make eval`, separate from the tests): reference sets in `eval/`, scored per feature.
- **Image checks** (`images.yml`): no secret or private file in any image layer, the redaction model loads offline,
  the nginx `/api/` proxy works.

No test needs a key or the network: providers are faked or replayed.

## Observability

The API and the worker write JSON logs to standard error (`timestamp`, `level`, `service`, `logger`, `message`, and
`trace_id` and `span_id` inside a trace; an exception is logged by its type and stack only, never its message), and
build one trace per run: the request that starts it, the queued job (the trace ID travels in the job), each stage
(`run.stage`: identity, collection, extraction, assessment) and each provider call. Spans, metrics and logs hold
identifiers, statuses and counts only: attributes come from an allow-list, never from a request body, a prompt, a
source text or a supplier name. SDK debug logging (`ANTHROPIC_LOG`, `PERPLEXITY_LOG`, etc.) is switched off at start.

Settings (names only; values in the environment):

- `OTEL_EXPORTER_OTLP_ENDPOINT`: base address of an OTLP/HTTP collector, for example `http://localhost:4318`. Empty
  (the default): nothing is exported and the application runs as usual. Credentials for a collector, if it needs
  any, go in `OTEL_EXPORTER_OTLP_HEADERS` (read by the OpenTelemetry SDK).
- `TELEMETRY_EXPORT_TIMEOUT_SECONDS`: how long one export may take before it is dropped (default 5). Export runs
  in background threads, so an unreachable collector never fails or slows a request or a run.
- `DATABASE_STATEMENT_TIMEOUT_SECONDS`: the longest a database statement may run (default 30); a database that
  accepts connections but does not answer gives a 503 (or a paused run), not a hanging request. Migrations run with
  no statement timeout. The access log (one line per request) has the method, the route template, the status and the
  duration, never the path or the query string; uvicorn's own access log is switched off.

Metrics (names as exported; Prometheus shows dots as underscores): `iscan.runs.started`, `iscan.runs.finished`
(attribute `iscan.status`: `completed`, `partial`, `insufficient_sources`, `stopped`, `failed`; a paused run is not
finished), `iscan.run.stage.duration` (seconds, by `iscan.stage`), `iscan.llm.tokens` (by `iscan.token_type`),
`iscan.llm.cost` (EUR), `iscan.llm.calls` (by `iscan.outcome`), the LLM ones by role, provider and model, and
`iscan.http.requests` (by route template and status; a rise in 503 covers a database that does not answer).

The profile-run failure rate (what the alert of #53 reads) is failed runs divided by finished runs over a window.
In PromQL, with the usual conversion of names:

```
sum(increase(iscan_runs_finished_total{iscan_status="failed"}[1h])) / sum(increase(iscan_runs_finished_total[1h]))
```

It has no value, hence no alert, when no run finished in the window. `app.telemetry.failure_rate` computes the same
quantity from the counts and is covered by a test.

For a local collector, point the endpoint at any OTLP/HTTP receiver, for example an OpenTelemetry Collector with the
`otlp` receiver on port 4318. The optional Docker Compose telemetry stack (Collector, Prometheus, Loki, Tempo,
Grafana) is follow-up #167.

**Alert and on-call agent (dev, #53).** A Cloud Monitoring alert policy, kept as code in
`deploy/monitoring/failure-rate.dev.json` and applied with `make alert-apply ENV=dev`, fires when more than half of
the profile runs finished in 15 minutes failed (at least 3 runs, held 5 minutes). It emails the owner and calls a
small relay (`deploy/alert-relay`, standard library only) that starts `.github/workflows/oncall.yml`. That workflow
collects the telemetry with a read-only account, lets Claude Code diagnose it as data (no cloud credential, read-only
repository access), opens one issue labelled `incident` with the schema-checked report and, when the agent proposes
a fix, a pull request for the owner. It never merges or deploys. The dev-only switch `FAULT_INJECTION_FAIL_RUNS`
makes runs fail on purpose for a drill; the application and `deploy/deploy.sh` refuse it outside dev. Set-up, drill,
replay and switching off: [`_docs/operations/oncall-runbook.md`](../_docs/operations/oncall-runbook.md).

Diagnostic for a provider response that fails validation: `make provider-shape CONFIG=<retrieval configuration id>`
makes one retrieval call on a synthetic public query and writes the shape of the response (field names, types, string
and list lengths; no text, no URL, no key) to `diagnostics/` (git-ignored), which is safe to share. Only this command
writes it; the application never does. Do not type the key on the command line (it stays in the shell history):
export it first through a hidden prompt (in zsh, `read -s "PERPLEXITY_API_KEY?Key: "; export PERPLEXITY_API_KEY`) or
load it from your own secret store, then run the command. It uses the same approved configuration file, price table
and name-detection model as a live `make eval`.

Check that a structuring configuration accepts the app's requests: `make provider-check CONFIG=<structuring configuration id>`
makes one tiny synthetic structured call (a schema with the same kind of constraints as the app's) and prints `OK`, or
the provider's error type and message, and nothing else (no prompt, no answer, no key). Set the key as above, through a
hidden prompt (for Anthropic, `read -s "ANTHROPIC_API_KEY?Key: "; export ANTHROPIC_API_KEY`), never on the command line.
A call the provider rejects is logged by the application, for every provider, with the provider's error type and message
(they describe the request, never its content).

## Deployment

The hosted instance runs on Google Cloud Run (EU) with a Neon PostgreSQL database (EU). Setup is done once by the
owner with the step-by-step [owner guide](../_docs/operations/owner-deployment-guide.md); the reasoning behind sizes,
the worker and telemetry is in [`_docs/operations/cloud-run-sizing.md`](../_docs/operations/cloud-run-sizing.md).

- **Dev**: every push to `main` whose CI run is green runs `.github/workflows/deploy-dev.yml`: build the API,
  worker and frontend images, check them (`deploy/check_image.py`: no `.env`, private key, `_private/` content or
  credential pattern in any layer; size report), push them to Artifact Registry, migrate the dev database
  (`python -m app.migrate`, a Cloud Run job), deploy, call `GET /health`. The new revision gets traffic only after
  its health check passes.
- **Production**: manual (`.github/workflows/promote-prod.yml`), behind the GitHub environment `production` with a
  required reviewer. It deploys the exact image digests running in dev, with the same migration and health gates.
  Rollback: send traffic back to the previous revision (guide, step 16). An API that starts on a database migrated by
  a newer version skips the migrations and logs a warning; the migration job fails instead.
- **Until Google Cloud is set up** (repository variables `GCP_PROJECT_ID`, `GCP_REGION`,
  `GCP_WORKLOAD_IDENTITY_PROVIDER`, `GCP_DEPLOY_SERVICE_ACCOUNT`) the deployment workflows print a notice and skip;
  CI stays green.
- **No long-lived key anywhere**: GitHub signs in to Google Cloud with Workload Identity Federation. Application
  secrets (database URL, administrator, provider keys) live in Google Secret Manager as `iscan-<env>-<name>`, are
  passed to the services by name at run time and never enter an image, a workflow or a file.
- **Settings** per environment are in `deploy/env/` (`*.yaml`: application settings by name; `*.conf`: Cloud Run
  sizing). The API and the worker are one image; the frontend image takes `API_UPSTREAM_URL` at start, so the same image
  serves every environment.
- **Images CI** (`.github/workflows/images.yml`) builds the images on the runner for every change to them, checks
  them, and runs a redaction smoke test inside the built backend image, offline and with a 4 GB memory limit; the
  load time and peak memory appear in the run summary.
- **Telemetry**: Google Cloud Trace and Cloud Monitoring through an OpenTelemetry Collector sidecar
  (`deploy/collector`); the application setting is `OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318`.
- **One address**: the browser talks to the frontend service only; its nginx forwards `/api/` to the API service
  (`frontend/deploy/`), so the session cookie stays on one site and no domain name is needed
  (`cloud-run-sizing.md`, "One address"). `deploy/check_proxy.py` tests this on the built image in CI.
- **Worker on demand (#200)**: the worker is a Cloud Run job `iscan-worker-<env>` (same image, service account,
  settings, secrets and telemetry sidecar as the former worker pool; `python -m app.worker --until-empty`, 1 task, no
  retry, task timeout 3600 s). The API starts one execution after each commit that queues work (start or resume a
  run, ask for fit or recommendations), through the Cloud Run Admin API with its service account's token; the
  execution processes the queue and exits once it has stayed empty for one poll interval. A failed start is logged
  as a warning and never fails the request; the work stays queued. The deploy never executes the job.
  - **IAM**: `deploy/deploy.sh` grants the runtime service account `roles/run.invoker` on that job only (no
    project-level role) and sets `WORKER_JOB_NAME=projects/<project>/locations/<region>/jobs/iscan-worker-<env>` on
    the API. The deployer service account needs `roles/run.admin` (it has it) to set that grant.
  - **What a run costs in compute**: the worker (4 vCPU, 4 GiB) and its sidecar (1 vCPU, 512 MiB) only while an
    execution runs: the start (image pull and model load, about a minute or more), the run, and one poll interval.
    Nothing while no run is waiting. Each execution is capped at one hour; `RUN_BUDGET_EUR` still caps each run's AI
    cost.
  - **The old worker pool**: no longer deployed. The deploy keeps it at zero instances if it still exists;
    deleting it is the owner's step, once, per environment:
    `gcloud beta run worker-pools delete iscan-worker-dev --region="$REGION"` (then `prod`).
  - **A run that waits**: a job left by a crashed execution is taken again once its lease has expired, by the next
    execution (the next request that queues work). To move it on at once:
    `gcloud run jobs execute iscan-worker-dev --region="$REGION"`.
  - *To confirm at the first deploy*: that the telemetry sidecar stops when the worker exits, so an execution ends
    with the queue (check the duration of the first executions in the console; see `cloud-run-sizing.md`).

### Cost guardrails (hosted instance)

- **Per run:** `RUN_BUDGET_EUR` caps the AI and search cost of one run (dev and prod: 1.5).
- **Per worker execution:** the worker job stops after one hour at most (`--task-timeout 3600`, #200).
- **Per month, whole instance:** `MONTHLY_SPEND_CAP_EUR` (dev and prod: 20). Past it, new runs are refused with the reason
  shown; a run in progress finishes, but a paused run cannot be resumed.
- **Per organisation:** set a profile quota when you create an organisation (none set means
  unlimited). For a prospect's trial, use **3**
  (owner decision, 21 Nov 2026). Runs that end in "insufficient sources" do not count.
- **Outside the app (owner, in the consoles):** a Google Cloud budget alert on the project, and a monthly spend limit
  at each AI and search provider. The provider limits are hard caps; the Google budget only alerts.

### Hosted instance: the administrator sees no profile content (#203)

On a hosted instance (`INSTANCE_MODE=hosted`) the administrator account sees run metadata only: status, dates, cost
and errors, with "(name not shown)" in place of the supplier. Every endpoint that returns or changes profile content
(facts and quotes, assessment and recommendations, notes and buyer inputs, sources, the card and its PDF, the
comparison, identity sessions and candidates), and starting an identity session, a run, a resumption or a drafting,
answers 403 "Profile content is visible to the members of the organisation only." The workspace shows the runs
without links, and "New profile" is disabled with that reason. Runs the administrator made before this change stay
in its organisation but are no longer readable by it; re-run them from a member account. No path lets an
administrator read another organisation's content. A self-hosted instance is unchanged: its local administrator
reads and runs in the default organisation.

**Owner's test account.** To judge supplier cards while developing, use a member account of an organisation you
control. The administrator area has no screen yet, so the first two steps go through the API, signed in as the
administrator (`$APP` is the frontend address of the instance, for example the dev Cloud Run URL):

1. Sign in and create the organisation (for example "Owner test"); note its `id` in the answer:

   ```sh
   curl -sc admin.cookies -H 'Content-Type: application/json' \
     -d '{"email": "<administrator email>", "password": "<administrator password>"}' "$APP/api/auth/login"
   curl -sb admin.cookies -H 'Content-Type: application/json' \
     -d '{"name": "Owner test"}' "$APP/api/admin/organisations"
   ```

2. Invite a member address you control (a `+test` alias works); the answer's `link` is shown once:

   ```sh
   curl -sb admin.cookies -H 'Content-Type: application/json' \
     -d '{"email": "<your member address>"}' "$APP/api/admin/organisations/<organisation id>/invitations"
   ```

3. Open the `link` in a browser (a private window, so the administrator session stays apart), choose a password
   and accept: accepting signs you in as that member. The `link` has the form `<origin>/invitations#<token>`: copy
   it whole, including the `#` part, which carries the token. The page removes it from the address bar at once, so
   a reload shows "This invitation link cannot be used"; open the link again from where you copied it. A link in
   the old format (`<origin>/invitations/<token>`) no longer works: create a new invitation (step 2) instead.
4. From then on, sign in with that member address to start and review profiles. Delete `admin.cookies` afterwards.

*Activation*: a new organisation on a hosted instance starts `pending_activation`, and its runs are refused ("not
activated yet") until it is activated. The activation flow (spec, Flow 2) is not built yet, so until it is, either
activate the test organisation by hand in the instance's database (one statement, as the owner:
`UPDATE organisations SET status = 'active' WHERE name = 'Owner test';`), or invite the member address into the
administrator's own organisation (the default organisation, created active) instead of a new one.
