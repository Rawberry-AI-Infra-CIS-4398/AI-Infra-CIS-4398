RAWBERRY STANDALONE API - START HERE

Hosted API documentation: https://runberry-694004167309.us-east4.run.app/docs
Hosted API base URL: https://runberry-694004167309.us-east4.run.app
The executable below starts a separate local instance, not the hosted service.

WINDOWS QUICK START
1. Extract the entire ZIP into a writable folder. Keep RAWBerry.exe and the
   _internal and config folders together. Do not run the executable inside the ZIP.
2. Double-click RAWBerry.exe, or run it from PowerShell:
     & 'C:\path\to\RAWBerry\RAWBerry.exe'
3. Leave the console running. Open http://127.0.0.1:8000/docs in a browser.
4. Stop with Ctrl+C in that console. No Python installation is needed.

If port 8000 is occupied, run RAWBerry.exe --port 8001 instead and use that URL.
Settings are loaded from config/settings.json beside the executable, independently
of the terminal's working directory. --config accepts another settings file path.
Existing environment variables take precedence; inherited production settings can
change startup behavior. --host defaults to 127.0.0.1 for access on this PC only.

DEFAULT LOCAL DEMO MODE
The included settings use in-memory storage, mock AI, and developer key
local-demo-key. That is a public demo value, not a production credential.
The API runs without a database or Gemini connection; its data disappears when
the process stops. /health returns healthy. /health/db returns 503 not_configured
because this demo intentionally has no PostgreSQL database.

Use X-User-ID: demo-user for personal routes. For example upload a TXT through
POST /upload, select education as domain, and create an education conversation.
Ask about the uploaded text through POST /chat using the conversation ID.
Mock answers demonstrate transport/context flow, not real Gemini intelligence.
Swagger's JS/CSS and ReDoc load from a CDN and therefore need internet to render;
the executable APIs, OpenAPI JSON, and all TXT/MD instructions remain available
offline. You can call /health and /openapi.json with a browser or HTTP client offline.

REAL DATABASE / GEMINI MODE
See README.txt for database setup, IAM, migrations, and model configuration.
Edit config/settings.json or supply environment variables. Set DATABASE_URL,
GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION, USE_MOCK_CHAT=false, GEMINI_MODEL,
and your own DEVELOPER_UPLOAD_API_KEY. Set APP_ENV=production for strict checks.
JSON values must be strings; backslashes in file paths need escaping in JSON.
Use Application Default Credentials on this PC or an authorized runtime identity.
Do not distribute personal/cloud credentials in this ZIP or commit filled-in settings.
The database schema/migrations are included under rawberry-db for operator setup.
The executable does not install PostgreSQL, run migrations, or embed cloud services.

WHAT IS INCLUDED
RAWBerry.exe and _internal: interpreter, Python modules, native libraries, and
the API's upload/chat-summary static assets. config/settings.json: editable demo
configuration. README.txt: full release features, known issues, and setup guide.
rawberry-api/README.md: route reference. BUILD-INFO.json: source/platform details.
DEPENDENCIES.txt: resolved build environment versions. The API is a local server,
not a complete desktop EDU/MED frontend. There is no separate frontend executable.

This archive is platform-specific. Windows x64 is verified on the build machine;
Linux/macOS source/container support does not imply a verified native ZIP for those
systems. Build and verify on each OS before distributing a native archive there.

REBUILD FROM SOURCE
The source-installation and test commands in README.txt require a separate clone
of the repository; this native ZIP supplies the runtime, not the full source tree.
Use a clean Python 3.12+ virtual environment, then from the repository root:
  python -m pip install -r rawberry-api/requirements.txt pyinstaller==6.22.0
  python tools/build_release.py --version 1.0.0
  python tools/verify_release.py dist/RAWBerry-v1.0.0-Windows-x64.zip
  python tools/release_audit.py dist/RAWBerry-v1.0.0-Windows-x64.zip
The build rejects sensitive-file/pattern matches and scrubs upstream native build
paths in generated library copies. Verification reports contain artifact names
and results, without absolute extraction paths or local log locations.
The output is under dist, which is ignored by Git. Build with the target OS and
architecture's Python; PyInstaller is not a cross-compiler. No Makefile is required.
