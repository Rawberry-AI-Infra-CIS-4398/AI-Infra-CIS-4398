# RAWBerry API

FastAPI backend for medical and education document retrieval, Gemini chat,
conversation history, and read-only conversation sharing.

Hosted API: https://runberry-694004167309.us-east4.run.app

Interactive documentation: https://runberry-694004167309.us-east4.run.app/docs

The standalone executable runs a separate local instance; it does not launch or
reconfigure the hosted service.

See the [release README](../README.txt) for the implemented feature inventory,
known bugs/limitations, and complete build, installation, and deployment instructions.

## Run locally

Requires Python 3.12+. From the repository root:

```powershell
.\run.ps1 -InstallDependencies
```

For later runs, use `.\run.ps1`. Alternatively, from `rawberry-api`:

```powershell
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000/docs> for request schemas and interactive testing.
See [run.md](run.md) for Google Cloud setup and [the database README](../rawberry-db/README.MD)
for PostgreSQL schema setup.

## Configuration

Set environment variables before starting the API; `.env` files are not loaded automatically.

| Variable | Purpose |
| --- | --- |
| `DATABASE_URL` | PostgreSQL connection string. Required in production. Locally, omitting it uses temporary in-memory storage that is not shared between processes. |
| `DEVELOPER_UPLOAD_API_KEY` | Secret required for shared corpus uploads. Developer uploads are disabled if unset. |
| `USE_MOCK_CHAT` | Defaults to `true` locally. Production requires an explicit `false` (`0`, `no`, or `off` also accepted). Real chat requires a Google Cloud project. |
| `APP_ENV` | Set to `production` to require persistent storage and real chat. Cloud Run automatically enables these checks through its `K_SERVICE` variable, regardless of `APP_ENV`. |
| `GOOGLE_CLOUD_PROJECT` | Google Cloud project for Vertex AI. |
| `GOOGLE_CLOUD_LOCATION` | Vertex AI location; defaults to `global`. |
| `GEMINI_MODEL` | Chat model; defaults to `gemini-2.5-flash`. |
| `CHAT_RATE_LIMIT` | Maximum POST `/chat` requests per user per window; defaults to 20. |
| `UPLOAD_RATE_LIMIT` | Maximum POST `/upload` requests per user per window; defaults to 10. |
| `RATE_LIMIT_WINDOW_SECONDS` | Rolling rate-limit window; defaults to 60 seconds. All three rate-limit values must be positive integers. |

Rate limiting applies only to POST `/chat` and POST `/upload`, with separate
allowances per user and endpoint. POST `/uploadedu` and POST `/uploadmedical`
retain their developer-key checks and are not rate limited by this middleware.
Blocked requests receive HTTP 429 with `error_code: RATE_LIMITED` and a
`Retry-After` header in seconds. Each bulk upload batch counts as a request;
previously completed batches remain uploaded if a later batch is blocked.
Counters are local to each server process and reset on restart; they are not
shared across Cloud Run instances.

PostgreSQL mode requires the supplied database schema and Vertex AI access for
embeddings, even when chat responses are mocked. Apply the baseline schema and all numbered migrations before startup; the API does not apply migrations.
Local development uses Application Default Credentials; Cloud Run uses its service account.

Production startup fails if `DATABASE_URL` is missing, mock chat is enabled or
not explicitly disabled, or the Google Cloud project is missing. The configured
PostgreSQL database must also pass the existing schema-readiness check. These
checks do not make a Gemini request or verify Vertex AI permissions at startup.

## Authentication boundary and user context

Authentication and account management belong to the upstream application.

- User data routes require `X-User-ID`, supplied by the authenticated upstream backend or gateway.
- IDs are case-sensitive, 1-128 printable ASCII characters without spaces. The reserved IDs `corpus:medical` and `corpus:education` cannot identify users.
- `X-User-ID` is not authentication. The upstream service must strip client-supplied identity headers, supply the authenticated user's ID, and restrict direct API access.
- Shared corpus POST routes (`/uploadedu`, `/uploadmedical`) require `X-Developer-Key` matching `DEVELOPER_UPLOAD_API_KEY`; they do not require `X-User-ID`. Personal POST `/upload` requires `X-User-ID` instead. Keep the developer key out of frontend code and Git.
- `/`, `/health`, `/health/db`, and documentation routes require neither header. Cloud Run IAM access rules still apply.

In Swagger, enter the appropriate header under **Try it out**. JSON request bodies
reject extra fields; identity belongs in the header, not the body.

## Routes

| Route | Purpose |
| --- | --- |
| `GET /` | Return the API status message and endpoint list. |
| `GET /health` | Check that the API process is running. |
| `GET /health/db` | Check connectivity to the configured PostgreSQL database. |
| `POST /uploadmedical` | Upload source documents, including source JSON files, to the shared medical RAG corpus. |
| `POST /uploadedu` | Upload source documents, including education JSON files, to the shared education RAG corpus. |
| `POST /upload` | Upload personal PDF, DOCX, or TXT files; requires `X-User-ID` and multipart `domain` (`medical` or `education`). |
| `GET /upload` | List the current user's document metadata; requires `X-User-ID` and query parameter `domain` (`medical` or `education`). |
| `GET /uploadmedical` | List metadata for medical source documents. |
| `GET /uploadedu` | List metadata for education source documents. |
| `GET /me/system-prompt` | Read the current user's response preferences. |
| `PUT /me/system-prompt` | Set or clear the current user's response preferences. |
| `POST /conversations` | Create a conversation with a fixed medical or education domain. |
| `GET /conversations` | List the current user's non-expired conversations. |
| `DELETE /conversations/{conversation_id}` | Permanently delete an owned conversation, its messages, and sharing access. |
| `GET /conversations/{conversation_id}/messages` | Read the owner's saved conversation messages. |
| `GET /conversations/{conversation_id}/timeline` | Read a paginated timeline of an owned conversation. |
| `POST /chat` | Stream progress updates and Gemini answer chunks over SSE, then save the completed exchange. |
| `PUT /conversations/{conversation_id}/shares` | Replace the users granted read-only access to an owned conversation. |
| `GET /conversations/{conversation_id}/shares` | List users granted access to an owned conversation. |
| `GET /shared` | List conversations shared with the current user. |
| `GET /shared/{conversation_id}` | Read a conversation and its messages shared with the current user. |
| `GET /shared/{conversation_id}/timeline` | Read a paginated timeline of a conversation shared with the current user. |
| `GET /docs` | Open the interactive Swagger API documentation. |
| `GET /redoc` | Open the ReDoc API reference. |
| `GET /openapi.json` | Return the machine-readable OpenAPI specification. |

## Chat and history

Create a conversation with `POST /conversations` and `X-User-ID`:

```json
{"title": "Research questions", "domain": "education"}
```

`domain` is required (`medical` or `education`) and stays fixed. The title is optional.
Use the returned `id` in `POST /chat` with the same user header:

```json
{
  "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
  "message": "What do the education sources say?"
}
```

`/chat` always returns `text/event-stream` (SSE). It sends `status` events:
`received`, `generating`, then `completed` or `failed`. Every status and delta event
includes integer `elapsed_ms`: elapsed server time since the chat handler started,
including turn preparation and generation. It excludes request validation and network
transit, is measured with a monotonic clock, and is not stored in the database.
The frontend can run its own timer for a continuously updating display.
Between those statuses,
`delta` events carry answer text as Gemini generates it. Append each `delta` to
the displayed answer; chunk boundaries may split words and do not necessarily
match individual tokens.

The completed status includes `conversation_id`, `turn_id`, `reply`,
`retrieval_match_percent`, `sources`, `retrieved_sources`, and `answer_support` in its `response` object.

`retrieval_match_percent` is the highest current-question passage similarity multiplied
by 100, rounded to the nearest whole percent (ties to even). It describes retrieval
relevance, not model confidence, factual accuracy, or verified answer support. No
retrieved passages means `null` and empty source lists. The API streams an
insufficient-context reply without calling Gemini.
In-memory hash retrieval and PostgreSQL model embeddings can produce different scores.

`sources` lists the passages referenced by inline citations such as `[1]`.
Each entry keeps the existing chat citation fields, including `citation_id`,
`authors`, and `passage`. `retrieved_sources` lists every passage supplied to the
model (up to the existing
three-passage limit), in retrieval order. `filename` is exactly the uploaded filename,
read from storage. The model receives these source labels beside the passages and is
instructed to use them when asked about filenames and locations.
Each entry includes `document_id`, `filename`,
`page_number` (null for TXT/DOCX), zero-based `chunk_index`, and `excerpt` (the supplied
chunk text), `source_start_line`, and `source_end_line` (inclusive, starting at 1).
PDF line numbers refer to extracted text and restart on each page; TXT/DOCX line
numbers span the extracted document. They may differ from visual wrapping or printed
line labels in the PDF. Blank lines count toward the original extracted locations,
even when cleaning collapses them. These ranges cover the supplied passage, rather
than identifying exactly which lines the model relied on. Line ranges are null for
older documents without a saved extraction map; re-uploading a document creates one.
Multiple passages can reference the same document. This is a context
list, not a list of verified supporting claims. Earlier conversation context is not
included in the current score or source list.

Swagger displays **Claim support** immediately below **Retrieval match**.
Claim support is `claim_support_percent`, the percentage of all factual answer claims
judged supported. For example, three supported claims out of five score 60%.
Partial scores round to a whole percentage between 1% and 99%. A verified exact
quote counts as supported when Gemini omits the assessment. Paraphrases qualify
when a quote checks out against the retrieved passage and Gemini assesses it as
supporting the whole claim. Digit-written values in the answer must appear in the
quoted text and its enclosing sentences. Claims with conflicting, missing, or
insufficient evidence count toward the total and receive zero credit. This is a
model estimate.

Gemini proposes evidence and assessments in a trailing section of the same
streamed response. RAWBerry keeps that section out of the visible reply and
checks each quote against its cited passage. Quotes can span adjacent sentences.
Individually cited sentences on the same line count as separate claims. RAWBerry
uses their citation labels to assign proposed evidence and skips ambiguous
proposals when several claims share a label and the quote cannot identify one.
The support check tolerates straight or curly quotation marks and missing spaces
between sentences, which can occur in extracted text. A quote needs complete
surrounding sentences so the reader can see any qualifications. Swagger displays
the original surrounding text with the filename and PDF page when available.

The existing `answer_support.percent` and `verified_claims` fields measure exact
quote coverage. A `citation` accompanies a match between the answer and a
complete source sentence. The `source_quote` field carries a separately checked
quote when its wording differs. The `reason` field preserves the outcome of the
exact quote check.

A completed answer shows **Unavailable** when RAWBerry cannot assess any claim.
This includes answers with no factual claims, no retrieved passages, or neither a
verified exact quote nor an assessment backed by checked evidence. A completed check
with no supported claims displays **0%**. Saved turns display the score stored at
generation time.

```json
{
  "conversation_id": "550e8400-e29b-41d4-a716-446655440000",
  "turn_id": "550e8400-e29b-41d4-a716-446655440001",
  "reply": "The registry code is PINE-724.",
  "retrieval_match_percent": 83,
  "answer_support": null,
  "sources": [],
  "retrieved_sources": [{
    "document_id": "550e8400-e29b-41d4-a716-446655440002",
    "filename": "registry.pdf",
    "page_number": 2,
    "chunk_index": 1,
    "excerpt": "The registry code is PINE-724.",
    "source_start_line": 12,
    "source_end_line": 12
  }]
}
```

The same fields appear in the stream's completed `response` and are saved with the
answer for history and shared conversation reads. User messages and older assistant
messages without retrieval metadata have `retrieval_match_percent: null` and
`answer_support: null`. History preserves existing inline citations and returns
saved retrieval snapshots when available, without rerunning retrieval.
The stream reports progress and answer deltas; clients must inspect its final status
event to determine success.

```text
event: delta
data: {"request_id":"...","conversation_id":"...","turn_id":"...","delta":"Hello"}

event: delta
data: {"request_id":"...","conversation_id":"...","turn_id":"...","delta":" world"}

```

The final `completed` status includes the full saved answer in `response.reply`;
use it to confirm or replace the assembled text, rather than appending it again.
On `failed`, any displayed partial text is incomplete and is not saved as an
assistant reply. A stream ending without either final status is interrupted;
check history before retrying. The endpoint requires a POST-capable streaming
client with `X-User-ID`; the browser's native `EventSource` cannot make that POST.
Existing `/chat/status` and `/chat/stream` clients must switch to `/chat`; those routes have been removed.

Real streaming requires `USE_MOCK_CHAT=false` and a configured Google Cloud project.
Mock mode emits chunks of its local echo response without calling Gemini.

The endpoint saves the question before generation and the answer on success.
Failed questions remain in history with `status: "failed"`. History includes
ordered messages with role, content, turn ID, status, and timestamp.

- `GET /conversations` lists the user's conversations, including titles and descriptions.
- `GET /conversations/{conversation_id}/messages` returns an owned conversation's messages.
- `DELETE /conversations/{conversation_id}` requires the owner's `X-User-ID` header and returns **204 with no body**. Missing, expired, already deleted, or another user's conversations return 404. No JSON body is required.
- Deletion removes saved turns, messages/citations, and sharing access; uploaded documents and response preferences remain. A pending generation cannot restore a deleted conversation.
- The first successful exchange supplies a short description; the title remains caller-supplied.
- Conversations expire after **7 days of inactivity**. Reading history does not extend this period. Expired conversations are inaccessible; physical deletion requires running `python -m app.cleanup_conversations` from `rawberry-api` with `DATABASE_URL` configured. Schedule this command to remove expired conversations regularly.
- Only one generation may run per conversation. Concurrent requests return 409; abandoned pending turns can recover after five minutes.
- Requests are not idempotent. Check history before retrying after a network failure; disconnecting does not guarantee cancellation.

Each conversation uses its own history and retrieves sources from its selected
shared corpus. Set response preferences using `PUT /me/system-prompt` with
`{"prompt":"Keep answers concise."}`; an empty prompt clears them. Preferences
apply to subsequent turns across the user's conversations.

## Conversation timelines

Use `GET /conversations/{conversation_id}/timeline` with the owner's `X-User-ID`,
or `GET /shared/{conversation_id}/timeline` with a recipient's `X-User-ID` and an
active sharing grant. Both return 404 for missing or expired conversations and
for callers without the required access. Revoking sharing removes timeline access.
These endpoints are read-only and do not extend the conversation's inactivity period.

Both accept optional query parameters:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `limit` | 50 | Maximum turns per page, from 1 to 200. |
| `after_ordinal` | 0 | Return turns whose ordinal is greater than this nonnegative number. |

For example, request `/conversations/{conversation_id}/timeline?limit=20`.
When `has_more` is true, pass `next_after_ordinal` as the next request's
`after_ordinal`. The last page has `has_more: false` and `next_after_ordinal: null`.
Invalid pagination parameters return 422.

The response includes `id`, `title`, `domain`, `description`, `created_at`,
`updated_at`, and `events`. The first page (`after_ordinal=0`) includes a
`session_created` event in addition to up to `limit` turn events. Turns are ordered
by ordinal and include `turn_id`, `occurred_at`, `status`, `completed_at`,
`prompt_preview` (up to 200 characters), and `reply_preview` (up to 300 characters).
An empty conversation has only its creation event on the first page.

Pending turns have null reply previews and completion timestamps. Failed turns
have null reply previews. To refresh a pending turn after generation finishes,
request its page again using the same cursor; advancing past its ordinal does
not return later updates to that turn. Use the existing messages endpoints for
full message content.

## Document uploads

Users upload personal files through `POST /upload` with `X-User-ID`, a required
multipart `domain` field (`medical` or `education`), and one or more `files`.
In Swagger, click **Try it out**, enter `X-User-ID`, choose a domain, and use
**Choose File** for each item. **Add string item** adds another file picker;
it is not a pasted-text field. For three PDFs, add three items and select one PDF
per item. Remove unused empty items. An invalid selected file rejects the whole batch.
The 201 response must contain one result per file, with its filename and document ID.
Confirm all returned IDs appear in `GET /upload` with the same user and domain;
personal uploads are not listed by `/uploadedu` or `/uploadmedical`.

Swagger automatically splits large selections for `/upload`, `/uploadedu`, and
`/uploadmedical` into sequential requests targeting **30 MiB or less**, including
a multipart overhead allowance. This stays below Cloud Run's **32 MiB HTTP/1
request limit**. Each file must still be at most **25 MiB**; the client checks
the whole selection before sending anything. Files are never split into fragments.

On success, Swagger combines the per-request results into one 201 response array.
Each request is atomic, but the complete selection spans multiple transactions:
if a later batch fails, earlier batches remain stored. The error response contains
`uploaded` (completed results), `failed_files`, and `not_attempted_files` with
zero-based selection indices and filenames. Retry only the remaining files.
If `may_have_completed` is true, check `GET /upload` (or the matching corpus list)
before retrying because the last batch's result is uncertain. Only explicit 413
rejections of multi-file requests are split and retried automatically.

Frontend teams can use the same helper, served at `/static/upload-client.js`:

```html
<script src="https://YOUR_API_HOST/static/upload-client.js"></script>
```

```javascript
const uploadFetch = RAWBerryUploads.createUploadFetch();
const body = new FormData();
body.append('domain', 'education');
for (const file of selectedFiles) body.append('files', file);
const response = await uploadFetch('https://YOUR_API_HOST/upload', {
  method: 'POST', headers: { 'X-User-ID': authenticatedUserId }, body,
});
const result = await response.json(); // Array on success; detailed error on failure.
```

Call through the authenticated upstream backend as required by your deployment;
the helper does not authenticate user IDs or configure cross-origin access. Shared
corpus uploads must keep developer credentials in trusted tooling. Raw curl/API
requests are not automatically split: keep their combined size below the platform
limit. Increasing the server's per-file limit does not bypass Cloud Run's limit.

Client tests: `node --test tests/e2e/upload-client.test.mjs` from the repository root.

For example, from a terminal with two local TXT files:

```powershell
curl.exe -X POST "http://127.0.0.1:8000/upload" -H "X-User-ID: alice" -F "domain=education" -F "files=@first.txt" -F "files=@second.txt"
```

List those files with `GET /upload?domain=education` (or `medical`) using the
same user header. Both methods use the same path; no `/documents` endpoint is exposed.
Personal uploads accept PDF, DOCX, and TXT. Chat searches the conversation's
shared corpus and that user's personal uploads in the same domain, then uses
the top three matches overall. Other users' uploads and other domains are excluded.
Existing personal documents without a domain tag are excluded from these domain-filtered
lists and searches; re-upload them with the appropriate domain. No schema migration is required.

Developers upload sources through `POST /uploadmedical` or `POST /uploadedu` using
`X-Developer-Key`. Send multipart form data under `files`, repeating that field for
multiple files. Let your HTTP client set the multipart boundary.

```powershell
curl.exe -X POST "http://127.0.0.1:8000/uploadedu" -H "X-Developer-Key: $env:DEVELOPER_UPLOAD_API_KEY" -F "files=@example.txt"
```

Supported files: **PDF, DOCX, and UTF-8 TXT**, up to **25 MiB per file**. Readable
text is extracted, cleaned, and chunked for retrieval. OCR is not supported.
Unreadable files or files with no readable text are rejected.

`/uploadedu` and `/uploadmedical` also accept **UTF-8 `.json` files**, with the same developer key,
multipart `files` field, and 25 MiB limit. Each file contains one source object:

```json
{
  "authors": ["Henretta, James A."],
  "institution": "",
  "text": ["First paragraph or fragment.", "Next paragraph or fragment."],
  "citation": "Full bibliographic citation",
  "title": "America's History, For the AP* Course",
  "header": "The Perils of War",
  "date_published": "2014-01-10T05:00:00.000Z",
  "date_added": "2026-09-13T23:50:21.443Z",
  "start_page": 188
}
```

Only `text` is required: a nonempty array of nonblank strings. Entries are
paragraphs/fragments, joined in order with paragraph breaks before cleaning,
chunking, and embedding. Metadata is not embedded as source text.

Other supported fields are optional: `authors` (string array), `institution`
(string or null), `citation`, `title`, `header`, and `source_id` (strings),
`date_published` and `date_added` (ISO 8601 timestamps with time zones, or null),
and `start_page` (positive integer or null). Unknown fields, arrays of source
objects, malformed JSON, and invalid field types return 400 `INVALID_EDU_JSON`
for education or `INVALID_MEDICAL_JSON` for medical.

Source fields are stored under each document's `metadata.education` or
`metadata.medical`, visible through GET on the corresponding upload path.
`date_added` remains a source-supplied date. An empty
institution becomes null. `start_page` is a source reference; chunk page numbers
remain null because fragments do not identify page boundaries. Saving citation
metadata does not automatically add citations to chat answers. Re-uploading adds
a new document, even if its optional `source_id` matches an existing document.

```powershell
curl.exe -X POST "http://127.0.0.1:8000/uploadedu" -H "X-Developer-Key: $env:DEVELOPER_UPLOAD_API_KEY" -F "files=@rawberry-api/examples/education-source.json;type=application/json"
```

Run this example from the repository root. JSON can be mixed with other supported
file types in a batch; one invalid file rejects the batch. Both developer upload
paths accept PDF, DOCX, TXT, and the same source JSON structure. Personal `/upload`
continues to accept PDF, DOCX, and TXT only.

Upload responses include document IDs, chunk counts, and `embedding_status`.
PostgreSQL mode reports `completed` after indexing succeeds; in-memory development
uses temporary hash-based retrieval and reports `pending`. Processing is synchronous.

Sources are shared within the medical or education corpus, independently of user
identity. Uploading adds documents; there is no replacement or deletion route.
GET on either shared upload path requires no identity or developer-key header and returns document metadata,
not file contents. Chat messages are history, not RAG source documents.

## Shared conversations

Owners grant read-only access to specific user IDs with
`PUT /conversations/{conversation_id}/shares`:

```json
{"user_ids": ["bob", "carol"]}
```

This replaces the entire recipient list. Omitted users lose access;
`{"user_ids":[]}` revokes everyone. A request accepts at most 50 recipient entries
and cannot include the owner.

Recipients use their own `X-User-ID` with `GET /shared` and
`GET /shared/{conversation_id}`. The detail response contains `conversation` and
`messages`. Recipients cannot send messages or manage sharing on the owner's chat.
Public share links are not supported, and access ends when the conversation expires.

Shared views receive no push updates. Poll the shared detail route every 15 seconds
and refresh when `conversation.updated_at` changes.

## Health checks

`GET /health` checks process liveness. `GET /health/db` opens a fresh PostgreSQL
connection and runs `SELECT 1`, returning:

| HTTP status | Response |
| --- | --- |
| 200 | `{"status":"healthy","database":"connected"}` |
| 503 | `{"status":"unhealthy","database":"not_configured"}` in memory mode |
| 503 | `{"status":"unhealthy","database":"unavailable"}` on connection or query failure |

The database probe uses a five-second connection timeout and a three-second
statement timeout. It does not verify Vertex AI or every application table.
If the startup database/schema check fails, the API cannot serve requests;
inspect startup logs instead.

## Errors

| Status | Meaning |
| --- | --- |
| 400 | Invalid, unreadable, empty, or unsupported file. |
| 403 | Missing or invalid developer upload key. |
| 404 | Missing, unauthorized, revoked, or expired resource. |
| 409 | Conversation already generating or a superseded turn. |
| 413 | File exceeds 25 MiB. |
| 422 | Missing/invalid user header or invalid request payload. |
| 429 | Per-user chat or personal-upload rate limit exceeded; respect Retry-After. |
| 503 | Storage/embeddings unavailable, uploads not configured, or database health check failed. |

After an SSE stream starts, generation failures arrive as a `failed` event rather
than a new HTTP error status. Internal database and provider details are not exposed.
