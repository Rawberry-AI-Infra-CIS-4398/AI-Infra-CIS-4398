# AI-Infra-CIS-4398

Hosted API: https://runberry-694004167309.us-east4.run.app

Interactive API documentation: https://runberry-694004167309.us-east4.run.app/docs

These addresses refer to the deployed Cloud Run service. The standalone executable
starts a separate local instance at http://127.0.0.1:8000 by default.

The submission's [plain-text release README](README.txt) lists implemented features,
known bugs and limitations, and complete local/container/Google Cloud build,
installation, configuration, cleanup, and verification instructions.

For the standalone Windows executable, extract `RAWBerry-v1.0.0-Windows-x64.zip`
and read `RAWBerry/START-HERE.txt`. Keep the executable, `_internal`, and `config`
folders together. No Python installation is needed to run that bundle. It defaults
to local mock/in-memory mode; real cloud services require configuration.
To rebuild: `python tools/build_release.py --version 1.0.0` in an environment with
the API dependencies and `pyinstaller==6.22.0`. Verify a fresh extraction with
`python tools/verify_release.py dist/RAWBerry-v1.0.0-Windows-x64.zip`.

RAWBerry provides backend API endpoints for document ingestion, chunking, RAG
retrieval, and AI model integration.

Reviewed medical and education documents enter RAG through `POST /uploadmedical` and `POST /uploadedu` (developer-only); pasted-text `/ingest` is not supported.
Chat questions and answers are stored separately as conversation history.

Authentication, login, registration, and account management belong to the upstream
application. This backend is responsible for user-scoped storage and retrieval
using trusted user context supplied by that application's backend or gateway.
User-scoped data endpoints require `X-User-ID` from that trusted upstream service. Storage,
retrieval, preferences, and persistent conversation histories are scoped to that ID.
The header itself is not authentication; upstream must prevent identity spoofing.

See the [API README](rawberry-api/README.md#authentication-boundary-and-user-context)
for the responsibility boundary and current limitations, the
[database README](rawberry-db/README.MD) for schema setup, and
[run instructions](rawberry-api/run.md) for local Google Cloud configuration.
See the [validation guide](docs/validation-and-testing.md) for backend,
database, and local QuagBot browser checks.
## Requirements
- Python 3.12+
- PostgreSQL with pgvector for persistence; Google Cloud credentials for real AI.
- Docker and Google Cloud CLI for container/cloud deployment; see [README.txt](README.txt).

Install all project dependencies from the repository root:

```powershell
python -m pip install -r requirements.txt
```

The root requirements include `rawberry-api/requirements.txt`, which owns shared
backend and ingestion dependencies. Keep additional dependencies for project
scripts and experiments in the root file. Add shared packages only to the API
file so local project installs and API CI receive the same requirements.

For an API-only installation (the same dependency set CI installs), run:

```powershell
python -m pip install -r rawberry-api/requirements.txt
```
