# CodePilot AI

FastAPI and Celery coordinate repository analysis and LangGraph proposal generation. The supported GitHub output is a **draft** on a new branch. Generated tests are text. This project has no isolated test runner, measured coverage or automatic merge.

```mermaid
flowchart LR
  UI[React] -->|Bearer| API[FastAPI]
  API -->|owner checks and decision| DB[(PostgreSQL)]
  API -->|ID after commit| Q[Redis]
  Q --> W[Celery]
  W -->|bounded graph| L[Model provider]
  W -->|optional search| V[Qdrant]
  W -->|proposal and revision| DB
  DB -->|conditional approval claim| W
  W -->|policy and unchanged base| G[GitHub draft]
  H[Signed webhook] -->|receipt and audit only| API
```

## Verify locally

Use Python 3.11 and Node 22. From the repository root, create a virtual environment and activate it, then run the following commands. Tests use an isolated SQLite database and mocked provider and queue boundaries.

```sh
cd backend
python -m pip install -r requirements-test.txt
python -m pip check
python -m pytest -q
python -m pytest -q tests/test_safety.py -k "restart or approve or stale or ownership"
cd ../frontend
npm ci --ignore-scripts
npm run build
```

CI also runs tests/test_postgres.py against an isolated PostgreSQL container. For the same test locally, use a disposable loopback cluster on port 55439 with a cp_test role allowed to create schemas in the postgres database. Set CP_TEST_PG_PASSWORD to its temporary password and optionally CP_TEST_PG_PORT. The test uses a random schema and removes it after the race. Never use a production database.

For local interactive use copy `.env.example` to `.env`, replace every sample secret and set a unique `SECRET_KEY` generated with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Leave GitHub credentials unset for read-only demos. Configure one supported LLM provider and its model in `backend/app/config.py` via environment. Review the data policy before enabling any provider. Run `docker compose up --build postgres redis qdrant backend worker frontend` with the service names from `docker compose config --services`. Use localhost ports 5173 and 8000. Register a local account. The worker needs the analysis, workflows and embeddings queues. Keep API and worker configuration in sync. Use a private development network and avoid exposing the broker or Flower.

## Request contract

See `/docs` and `/openapi.json`. Log in by posting form fields username (email) and password to `/api/v1/auth/login`. Use the returned access token in the Authorization bearer header for HTTP and streaming. Query tokens and caller-supplied GitHub tokens are unsupported.

1. POST `/api/v1/repositories/` with `{"github_url":"https://github.com/OWNER/REPO"}`. Wait for analysis. Only the creating local user can select this repository. Viewers cannot create or approve. Repository deletion is reserved for administrators and still requires ownership. GitHub independently enforces remote access.
2. POST `/api/v1/workflows/` with repository_id, task_description and workflow_type. Try analyze before full. Read the workflow, agent-runs and stream at `/api/v1/workflows/{id}` and its subpaths. The older projects and tasks APIs require the same bearer token and an explicit project. Unknown workflow types are rejected.
3. Only full and bug_fix may reach WAITING_FOR_APPROVAL. Review the displayed codegen files, base SHA and AI verdict. POST `/api/v1/workflows/{id}/approve` with `{"approved":false,"revision":"<result.revision>"}` to reject. A mismatched or already consumed decision returns 409. Approval is a conditional database update. Local PR metadata decisions never authorize GitHub writes.
4. `REQUIRE_EXECUTED_TESTS=true` is the default and prevents publication. There is no supported way to assert a passing test run. In explicitly authorized draft-only environments with no execution requirement the policy can instead allow reviewed drafts. Tests exercise this path only with mocks. The worker looks up a per-user fine-grained credential named `CODEPILOT_GITHUB_<uppercase UUID without hyphens>` at execution time. Limit access to the chosen repository, contents and pull requests. No global fallback. Review downstream CI before enabling drafts because a push may run repository workflows.

Source sampling is limited to three small files from the first 200 tree entries. This can miss relevant files or include sensitive code. Use only approved repositories and providers. Generated code is restricted to eight source or Markdown files and 16,000 bytes total. Create/modify only, ordinary file modes, no hidden paths. Refactoring suggestions, test drafts and docs are separate outputs. Model output and repository content are untrusted. The server enforces a fixed route and iteration budget. Optional embeddings can be skipped.

## Operations

- `/health` reports process liveness. `/ready` checks DB and Redis with 503 on failure. `/api/health` provides diagnostics including optional Qdrant. These do not prove worker or model availability.
- POST `/api/v1/github/webhook` requires a dedicated GITHUB_WEBHOOK_SECRET, HMAC-SHA256 over raw bytes, a delivery UUID and ping, push or pull_request. Limit 256 KiB. Receipt and audit share a transaction. Retry non-successful deliveries with the same ID. No workflow is enqueued.
- The durable checkpoint is the proposal in the workflow row. It supports cross-process approval, not mid-node replay. After queue errors refresh before deciding again. For stranded RUNNING or APPROVED rows stop the affected worker and reconcile the deterministic codepilot/{workflow UUID} branch and PR first. Never replay uncertain external writes blindly. There is no distributed transaction with GitHub.
- Before rollout drain legacy Celery messages and rotate any previously serialized credentials. Set a fresh signing key. The new github_deliveries table is created during DB initialization. Start fresh workflows for legacy rows lacking a revision. Roll back by stopping workers, disabling ingress, preserving DB snapshots and reverting the branch changes together. Keep unsafe legacy task routes inaccessible.
