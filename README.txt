RAWBERRY API - RELEASE README
Release documentation reviewed: December 7, 2026

Hosted API: https://runberry-694004167309.us-east4.run.app
Interactive documentation: https://runberry-694004167309.us-east4.run.app/docs
These are the deployed Cloud Run service addresses. The standalone executable
starts a separate local instance at http://127.0.0.1:8000 by default.

1. PROJECT AND TARGET ENVIRONMENTS

RAWBerry is the Python/FastAPI backend for medical and education document
retrieval and Gemini chat. This submission includes the API, PostgreSQL schema
and migrations, document-processing utilities, and tests. Login, registration,
and the EDU/MED user interfaces are supplied by upstream applications; they are
not installed by this repository's API setup.

Targets: Windows with PowerShell for local development; Linux/macOS with a
Python virtual environment; Linux containers on Google Cloud Run for deployment.
Users access the API through an HTTP client, upstream frontend, or Swagger UI.
No Makefile is supplied or required. Python installs through pip; the production
image builds through rawberry-api/Dockerfile. Commands below run from the cloned
repository root unless a different directory is explicitly specified.

2. IMPLEMENTED RELEASE FEATURES

* Medical and education shared RAG collections, plus user-owned personal uploads
  isolated by user ID and conversation domain.
* Multipart single/bulk PDF, DOCX, and UTF-8 TXT ingestion; developer EDU/MED
  endpoints additionally accept structured JSON, including medical body sections.
* Extraction, document cleaning, chunking, source metadata preservation, and
  original-file storage. Extraction maps preserve source line ranges when available.
* Vertex AI gemini-embedding-001 embeddings at 768 dimensions, PostgreSQL/pgvector
  similarity search, and retrieval of up to three passages across the selected
  shared corpus and the user's same-domain documents.
* Gemini chat (default gemini-2.5-flash) grounded in retrieved context. No matches
  produces an insufficient-context answer without a Gemini generation request.
* POST /chat streams SSE progress, incremental answer text, completion/failure,
  and elapsed_ms. Failures log server-side diagnostic tracebacks with request IDs.
* Saved conversation history, independent context per conversation, up to ten
  completed prior turns subject to a 12,000-character history budget, and saved
  user response preferences. Conversations have fixed medical/education domains.
* Inline source citations, retrieved-passage snapshots, source filenames and
  available page/line locations, retrieval-match percentage, and answer-support
  assessments with checked evidence quotes. Scores and source snapshots persist
  with completed turns and are available in history/shared reads.
* Conversation titles/descriptions, seven-day inactivity expiration, immediate
  owner deletion, and a separately schedulable physical-cleanup command.
* Read-only sharing with specified recipient user IDs, recipient-list replacement
  and revocation, and owner-only continuation of the original conversation.
* Paginated owner/recipient conversation timelines with creation and turn events,
  timestamps, statuses, and short question/answer previews.
* Per-user rolling rate limits for POST /chat and POST /upload, HTTP 429 errors,
  and Retry-After. Developer corpus uploads are excluded from this middleware.
* Swagger bulk-upload helper splits selections into smaller requests, combines
  successes, and reports partial failures. Shared helper is available to clients.
* Process/database health endpoints, production configuration enforcement,
  developer upload keys, safe client errors, Swagger, ReDoc, and OpenAPI schemas.
* Local mock chat/in-memory development mode, Docker packaging, backend/database
  tests, browser/client tests, and a GitHub Actions test workflow.

See rawberry-api/README.md for every route, payload, and detailed API behavior.
Features above describe this release, not unmerged branches or proposed work.

3. KNOWN BUGS, LIMITATIONS, AND DEPLOYMENT CAVEATS

* Rate-limit counters are per process, not shared across Cloud Run instances;
  restarts reset them. This is not a globally enforced production quota.
* When the current question retrieves no usable document context, the fallback
  bypasses Gemini even if prior conversation history could answer a recall
  question. This can interfere with conversational-memory demonstrations.
* Raw large HTTP/1 bulk requests can receive platform HTTP 413 before reaching
  the API. The Swagger/helper batching workaround is not automatically applied
  to arbitrary frontend or curl requests. Each file is limited to 25 MiB.
* Multi-request bulk selections are not globally atomic. Completed batches remain
  saved if a later batch fails or is rate limited. The helper does not automatically
  retry HTTP 429; inspect uploaded/failed/not-attempted results before retrying.
* Request retries are not idempotent: uploads can duplicate documents, and chat
  retries can add turns. Check stored results after an uncertain network failure.
* OCR is not implemented. Scanned/image-only documents need text extraction/OCR
  outside this release. JSON start_page does not establish every chunk's page.
* Retrieval match measures relevance, not factual confidence. Claim support is a
  model-assisted estimate; source checks do not establish real-world correctness.
  Older uploads/turns may lack line maps or saved assessment metadata; these fields
  may be null. Re-upload to obtain new extraction maps, at the cost of a new ID.
* Shared views are snapshots, not push subscriptions. Public anonymous share links
  are not implemented. There is no document replacement/deletion API.
* X-User-ID is trusted context, not authentication. Upstream must authenticate,
  supply the correct ID, prevent spoofing, and configure allowed network access.
  Cross-origin browser access is not automatically configured by this backend.
* Local memory storage is temporary and is not shared between workers. PostgreSQL
  mode requires real Vertex embeddings even when USE_MOCK_CHAT=true.
* /health/db checks connectivity, not every table or Vertex AI permission. Startup
  checks schema versions, but does not perform a live Gemini permission test.
* The cleanup command's help text still mentions 24 hours; its actual deletion
  threshold uses the shared seven-day constant in app/conversation.py.
* No release-wide dependency lock is supplied. The optional root requirements.txt
  includes separately pinned experiment dependencies; its fresh-install resolution
  has not been verified for this documentation update. The API Docker image and CI
  use rawberry-api/requirements.txt. Do not assume optional experiment setup was tested.

4. PREREQUISITES AND SOURCE INSTALLATION

Standalone Windows alternative (Python is not needed on the receiving PC):
Extract RAWBerry-v1.0.0-Windows-x64.zip completely, read RAWBerry/START-HERE.txt,
and run RAWBerry/RAWBerry.exe. Keep _internal and config beside the executable.
Settings default to local temporary memory/mock mode. The full cloud mode still
needs the PostgreSQL and Vertex configuration described below. Swagger UI loads
its browser library from a CDN; the API and README work without that CDN.
Build tooling: install API dependencies plus pyinstaller==6.22.0, then run
python tools/build_release.py --version 1.0.0. Rebuild on each target OS; only the
Windows x64 native archive is verified here. Verification tooling extracts to an
unrelated temporary folder and exercises the standalone executable:
python tools/verify_release.py dist/RAWBerry-v1.0.0-Windows-x64.zip

Install Git and Python 3.12 or newer (the Docker image and CI use Python 3.12).
For persistent storage, install PostgreSQL with pgvector and the psql client, or
use Docker's pgvector/pgvector:pg16 image below. For cloud deployment, install the
Google Cloud CLI and Docker, and obtain access to a billing-enabled GCP project.
Node.js 22 is optional and used for JavaScript/client tests, not API execution.

Clone the source (or extract the submitted archive and enter its root):
  git clone https://github.com/Rawberry-AI-Infra-CIS-4398/AI-Infra-CIS-4398.git
  cd AI-Infra-CIS-4398
  git rev-parse HEAD
Record the commit for the release being installed; a later main may differ.

Windows PowerShell:
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install --upgrade pip
  .\.venv\Scripts\python.exe -m pip install -r rawberry-api/requirements.txt

Linux/macOS:
  python3 -m venv .venv
  . .venv/bin/activate
  python -m pip install --upgrade pip
  python -m pip install -r rawberry-api/requirements.txt

Use the virtual environment's Python for subsequent commands. On Windows, either
activate it with .\.venv\Scripts\Activate.ps1 or use its full executable path.
The backend needs no compilation/make step after dependency installation.
Optional legacy ingestion/experiment scripts use the additional root requirements:
  python -m pip install -r requirements.txt
That optional installation is separate from the supported API runtime dependency set.

5. LOCAL CONFIGURATION AND STARTUP

A. Fast smoke test without cloud services (Windows PowerShell)
  $env:APP_ENV='development'
  $env:USE_MOCK_CHAT='true'
  Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
  $env:DEVELOPER_UPLOAD_API_KEY='local-demo-key'
  .\run.ps1
The launcher resolves its own directory, prefers the root virtual environment,
and supports -InstallDependencies, -NoReload, -Port, and -BindAddress.

Linux/macOS equivalent:
  export APP_ENV=development USE_MOCK_CHAT=true
  unset DATABASE_URL
  export DEVELOPER_UPLOAD_API_KEY=local-demo-key
  cd rawberry-api
  python -m uvicorn app.main:app --host 127.0.0.1 --port 8000

Open http://127.0.0.1:8000/docs. Memory mode loses data on restart and /health/db
returns 503 not_configured. This is expected, not a persistent installation.
Stop the server with Ctrl+C. Return to the repository root for the next steps.

B. Persistent PostgreSQL setup
One local database option, using a development-only password:
  docker run --name rawberry-postgres -e POSTGRES_USER=rawberry_dev -e POSTGRES_PASSWORD=local-dev-only -e POSTGRES_DB=rawberry_db -p 127.0.0.1:5432:5432 -v rawberry-pgdata:/var/lib/postgresql/data -d pgvector/pgvector:pg16
Wait until PostgreSQL is ready. The named volume persists data after container
restart; use stronger credentials for any nonlocal installation.

With psql installed, set the connection string and apply all SQL files in order:
  $env:DATABASE_URL='postgresql://rawberry_dev:local-dev-only@localhost:5432/rawberry_db'
  psql "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f rawberry-db/init/schema.sql
  psql "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f rawberry-db/migrations/retrieval_metadata_002.sql
  psql "$env:DATABASE_URL" -v ON_ERROR_STOP=1 -f rawberry-db/migrations/answer_support_003.sql
On Linux/macOS use export DATABASE_URL='...' and "$DATABASE_URL" instead.
The schema enables vector; the setup user needs extension/schema privileges.
Apply to rawberry_db, not the separate postgres maintenance database. The API
does not run migrations. For existing deployments, back up first and apply missing
numbered migrations; rerunning baseline alone does not upgrade existing tables.

C. Vertex AI and real chat
Enable the Vertex AI API in your GCP project and grant the runtime/developer
identity Vertex AI User (roles/aiplatform.user) or equivalent required permissions.
For local development:
  gcloud auth application-default login
  gcloud auth application-default set-quota-project YOUR_PROJECT_ID

Set environment variables in the shell running the API (PowerShell syntax):
  $env:GOOGLE_CLOUD_PROJECT='YOUR_PROJECT_ID'
  $env:GOOGLE_CLOUD_LOCATION='global'
  $env:GEMINI_MODEL='gemini-2.5-flash'
  $env:USE_MOCK_CHAT='false'
  $env:DEVELOPER_UPLOAD_API_KEY='YOUR_PRIVATE_UPLOAD_KEY'
  .\run.ps1 -NoReload
Choose a location where BOTH configured models are available. PostgreSQL uploads
and searches make embedding calls and require credentials, quota, and network access.
The API/launcher do not load .env automatically; exporting variables is required.

Configuration reference:
  DATABASE_URL: PostgreSQL connection URL; required for production persistence.
  APP_ENV: production enforces persistent PostgreSQL and real chat. K_SERVICE
    automatically enables production checks on Cloud Run regardless of APP_ENV.
  USE_MOCK_CHAT: true locally by default; production requires explicit false
    (0/no/off also disable mock). Real chat additionally requires a project ID.
  GOOGLE_CLOUD_PROJECT: Vertex AI project. GCLOUD_PROJECT and
    GOOGLE_CLOUD_PROJECT_ID are accepted aliases.
  GOOGLE_CLOUD_LOCATION: defaults to global.
  GEMINI_MODEL: defaults to gemini-2.5-flash.
  DEVELOPER_UPLOAD_API_KEY: server secret matched by X-Developer-Key on shared uploads.
  CHAT_RATE_LIMIT: defaults to 20 requests per user per rolling window.
  UPLOAD_RATE_LIMIT: defaults to 10 personal upload requests per user per window.
  RATE_LIMIT_WINDOW_SECONDS: defaults to 60; all rate values must be positive integers.
  TEST_DATABASE_URL: disposable integration-test database only, never production.
  PORT: container listen port, defaults to 8080 in the Dockerfile.
The embedding model/dimension pair is code-pinned; changing it needs re-embedding.

6. BUILD AND INSTALL THE CONTAINER

From the repository root:
  docker build -t rawberry-api:release -f rawberry-api/Dockerfile rawberry-api

For local memory/mock mode, create a private, uncommitted local-runtime.env file:
  APP_ENV=development
  USE_MOCK_CHAT=true
  DEVELOPER_UPLOAD_API_KEY=local-demo-key
Then run:
  docker run --rm --name rawberry-api-local -p 127.0.0.1:8080:8080 --env-file local-runtime.env rawberry-api:release
Open http://127.0.0.1:8080/docs. Do not commit runtime credential files. Real-cloud
containers additionally need DATABASE_URL, project settings, database reachability,
and Application Default Credentials supplied securely to the container. localhost
inside the API container is not the host machine's PostgreSQL address.

7. GOOGLE CLOUD PRODUCTION INSTALLATION

This is an operator procedure, not confirmation of the live project's settings.
Existing deployment names: project rawberryapi, region us-east4, service runberry,
Cloud SQL instance raberry-db, application database rawberry_db.

1) Enable Cloud Run, Cloud Build, Artifact Registry, Cloud SQL Admin, Vertex AI,
   Secret Manager, and Cloud Scheduler APIs. Create a PostgreSQL instance with
   pgvector support, application database rawberry_db, and database login. Apply
   the baseline and both migrations using Cloud SQL Studio or an authorized psql
   connection (for local access, use Cloud SQL Auth Proxy and its TCP port).
2) Create an API runtime service account. Give it Cloud SQL Client and Vertex AI
   User roles, plus Secret Manager Secret Accessor on its required secrets. Database
   permissions for its DATABASE_URL login are separate from these IAM roles.
3) Create Secret Manager secrets for DATABASE_URL and DEVELOPER_UPLOAD_API_KEY.
   A Unix-socket URL has this form (percent-encode special credential characters):
   postgresql://USER:PASSWORD@/rawberry_db?host=/cloudsql/PROJECT:REGION:INSTANCE
   For the existing instance the socket is:
   /cloudsql/rawberryapi:us-east4:raberry-db
4) Build and push a uniquely tagged image to an Artifact Registry Docker repository.
   Example PowerShell, after creating the repository and substituting real values:
     $imageUri='us-east4-docker.pkg.dev/YOUR_PROJECT/YOUR_REPOSITORY/runberry:RELEASE_TAG'
     gcloud auth configure-docker us-east4-docker.pkg.dev
     docker build -t $imageUri -f rawberry-api/Dockerfile rawberry-api
     docker push $imageUri
5) In Cloud Run, deploy that image as a service. Configure region, runtime service
   account, port 8080, and a request timeout sufficient for streamed generation
   (the existing deployment has used 200 seconds). Attach the Cloud SQL instance
   under Connections. Add both secret references under Variables & Secrets and
   set GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION, GEMINI_MODEL, USE_MOCK_CHAT=false,
   and the desired rate limits. Database settings are not inherited from a job.
6) Restrict invocation/ingress to the trusted upstream integration as appropriate.
   Upstream supplies authenticated X-User-ID. Give invocation permission to that
   backend identity. Do not expose developer keys in browser code. If cross-origin
   browser integration is required, arrange explicit origin/proxy handling.
7) Check startup logs for migration/configuration errors. Confirm the intended
   healthy revision receives 100% traffic (or select Latest for automatic routing).
   Compare image digest/commit when docs appear stale; building an image alone
   does not change serving traffic. Existing inline Cloud Build configuration is
   stored in the trigger; there is no repository cloudbuild.yaml. Confirm its branch
   and build/push/deploy steps. Avoid --set-env-vars unintentionally erasing settings;
   use targeted updates for existing service configuration.
8) Verify /health, /health/db, and an actual upload + real chat. A healthy database
   probe alone does not prove embeddings or Gemini generation work.

Scheduled physical cleanup:
Create a Cloud Run Job named conversation-cleanup with the SAME release image,
one task, the database secret, Cloud SQL attachment, and authorized service account.
Override command to python; arguments are separate entries:
  -m
  app.cleanup_conversations
  --batch-size
  500
Execute manually: expect deleted_conversations and exit code 0. Then use the job's
Triggers tab to add an enabled Cloud Scheduler trigger with cron 0 * * * * (hourly,
UTC). Give the scheduler identity Cloud Run Invoker on the job. Each execution
deletes at most 500 eligible conversations; increase batch size or frequency for
backlogs. API expiration works without this schedule, but physical deletion does
not. Update the job image separately when deploying changed retention behavior.

8. ACCEPTANCE CHECKS AND TEST COMMANDS

1) GET /health -> 200. Persistent mode: GET /health/db -> 200 connected.
2) POST /uploadedu with X-Developer-Key and multipart files containing a short TXT
   with a unique fact. GET /uploadedu should show the returned document ID and
   completed embedding status in PostgreSQL mode.
3) POST /conversations with X-User-ID: demo-user and body:
   {"title":"Release check","domain":"education"}
4) POST /chat with the same header and returned conversation ID, asking about the
   uploaded fact. Inspect SSE completed/failed, elapsed_ms, reply, and source fields.
5) Read messages and timeline. Share with another user ID, confirm read access and
   blocked continuation, revoke access, then confirm shared reads return 404.
6) DELETE the owned conversation -> 204; further reads should return 404.

Automated Python tests from the repository root, using the activated environment:
  python -m pytest tests rawberry-api/tests -p no:cacheprovider
For SQL integration, set TEST_DATABASE_URL to a disposable pgvector database first.
Tests create/drop isolated schemas and need appropriate privileges. Without this
variable database integration tests skip; this is not proof of database validation.
Tests use fakes for model calls; separately run the real-cloud acceptance check.

Optional upload-client JavaScript tests (Node.js 22):
  node --test tests/e2e/upload-client.test.mjs
Optional browser suite (see docs/validation-and-testing.md for target configuration):
  cd tests/e2e
  npm ci
  npx playwright install chromium
  npm test
Browser checks may need external frontend services; the Python API install does
not supply those applications. Return to the root afterward.

9. DATA LOCATION AND TROUBLESHOOTING

In Cloud SQL Studio choose rawberry_db, not postgres. document contains file
metadata, document_content original bytes, chunk.content processed text, embedding
vectors, and chat_session/chat_turn conversation data. All are in the public schema
for the standard deployment. Run SELECT current_database(), current_user; to verify.
Timestamps are timezone-aware and API UTC timestamps end in Z; convert in the UI.

503 developer uploads not configured: set DEVELOPER_UPLOAD_API_KEY. 403: check the
submitted X-Developer-Key. 503 storage unavailable: inspect server logs for database
or Vertex embedding failures. 409: conversation generation is already pending.
429: respect Retry-After. SSE failed after HTTP 200: inspect final event and logs;
do not treat HTTP 200 alone as generation success. No context: verify domain, owner,
indexed document text, and relevance before blaming the model.

10. ADDITIONAL DOCUMENTATION AND REFERENCES

rawberry-api/README.md - complete route and request/response reference.
rawberry-db/README.MD - schema, migration, and integration-test details.
docs/validation-and-testing.md - validation and optional frontend browser checks.
rawberry-api/Dockerfile - production image build definition.
.github/workflows/tests.yml - automated test environment.
Google Cloud Run / Cloud SQL connection instructions:
https://docs.cloud.google.com/sql/docs/postgres/connect-run
Google Cloud Run job scheduling instructions:
https://docs.cloud.google.com/run/docs/execute/jobs-on-schedule
Vertex AI access configuration:
https://docs.cloud.google.com/application-design-center/docs/configure-vertex-ai

This README records installation instructions and known release limitations; it
does not claim a fresh machine/cloud deployment was executed during its authoring.
