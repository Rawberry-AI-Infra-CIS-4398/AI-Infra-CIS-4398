"""Extract and smoke-test a standalone RAWBerry release using only Python's stdlib.

The executable is started with an unrelated working directory and development
configuration. Temporary extraction, working directory, and logs are retained so
that a failed verification can be inspected. No existing files are removed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import socket
import stat
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from uuid import uuid4
from xml.sax.saxutils import escape
import zipfile


class VerificationError(RuntimeError):
    """An actionable error that is safe to include in the public report."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise VerificationError(message)


def extract_archive(archive: Path, destination: Path) -> None:
    """Reject traversal, Windows drive paths, and symlinks before extracting."""
    with zipfile.ZipFile(archive) as bundle:
        for entry in bundle.infolist():
            name = entry.filename.replace("\\", "/")
            path = PurePosixPath(name)
            require(not path.is_absolute() and ".." not in path.parts
                    and not any(":" in part for part in path.parts),
                    "Archive contains an unsafe member path.")
            require(not stat.S_ISLNK(entry.external_attr >> 16),
                    "Archive contains a symbolic link.")
            target = (destination / name).resolve()
            require(target.is_relative_to(destination.resolve()),
                    "Archive member escapes the extraction directory.")
        bundle.extractall(destination)


def available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def clean_environment() -> dict[str, str]:
    """Do not accidentally contact an inherited production database or cloud API."""
    environment = os.environ.copy()
    remove = {
        "APP_ENV", "DATABASE_URL", "USE_MOCK_CHAT", "GOOGLE_CLOUD_PROJECT",
        "GCLOUD_PROJECT", "GOOGLE_CLOUD_PROJECT_ID", "GOOGLE_CLOUD_LOCATION",
        "GEMINI_MODEL", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_API_KEY",
        "GEMINI_API_KEY", "DEVELOPER_UPLOAD_API_KEY", "CHAT_RATE_LIMIT",
        "UPLOAD_RATE_LIMIT", "RATE_LIMIT_WINDOW_SECONDS", "K_SERVICE",
        "K_REVISION", "K_CONFIGURATION", "PORT", "PYTHONPATH", "PYTHONHOME",
    }
    for key in list(environment):
        if key.upper() in remove or key.upper().startswith("RAWBERRY_"):
            del environment[key]
    return environment


class LocalApi:
    def __init__(self, port: int) -> None:
        self.base = f"http://127.0.0.1:{port}"
        # Environment proxy settings must not redirect local verification traffic.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def request(self, path: str, *, method: str = "GET", data: bytes | None = None,
                headers: dict[str, str] | None = None, expected: int = 200,
                timeout: float = 15) -> tuple[dict[str, str], bytes]:
        request = urllib.request.Request(self.base + path, data=data,
                                         headers=headers or {}, method=method)
        try:
            response = self.opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            require(response.status == expected,
                    f"{method} {path} returned HTTP {response.status}; expected {expected}.")
            return dict(response.headers.items()), response.read()

    def json(self, path: str, *, method: str = "GET", payload: dict | None = None,
             headers: dict[str, str] | None = None, expected: int = 200, timeout: float = 15):
        outgoing = dict(headers or {})
        if payload is not None:
            outgoing["Content-Type"] = "application/json"
        _, content = self.request(path, method=method, headers=outgoing,
                                  data=json.dumps(payload).encode() if payload is not None else None,
                                  expected=expected, timeout=timeout)
        try:
            return json.loads(content)
        except (ValueError, UnicodeDecodeError) as error:
            raise VerificationError(f"{method} {path} did not return valid JSON.") from error


def make_pdf(text: str) -> bytes:
    """Small uncompressed PDF with a real text layer; no PDF tooling required."""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)").encode("ascii")
    stream = b"BT /F1 12 Tf 72 720 Td (" + escaped + b") Tj ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R] /Count 1 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(output))
        output += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(output)
    output += b"xref\n0 6\n0000000000 65535 f \n"
    output += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    output += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % xref
    return bytes(output)


def make_docx(text: str) -> bytes:
    """Minimal valid Word package, produced without python-docx on the verifier."""
    content = BytesIO()
    with zipfile.ZipFile(content, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>'
        ))
        archive.writestr("_rels/.rels", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>'
        ))
        archive.writestr("word/document.xml", (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f'<w:body><w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p></w:body></w:document>'
        ))
    return content.getvalue()


def multipart_files(files: list[tuple[str, str, bytes]]) -> tuple[str, bytes]:
    boundary = "rawberry-verification-" + uuid4().hex
    segments = [f'--{boundary}\r\nContent-Disposition: form-data; name="domain"\r\n\r\neducation\r\n'.encode()]
    for filename, media_type, content in files:
        segments.extend([
            (f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
             f'filename="{filename}"\r\nContent-Type: {media_type}\r\n\r\n').encode(),
            content, b"\r\n",
        ])
    segments.append(f"--{boundary}--\r\n".encode())
    return "multipart/form-data; boundary=" + boundary, b"".join(segments)


def parse_events(content: bytes) -> list[tuple[str, dict]]:
    events = []
    for block in content.decode("utf-8").replace("\r\n", "\n").split("\n\n"):
        event_type = "message"
        data = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_type = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
        if data:
            events.append((event_type, json.loads("\n".join(data))))
    return events


def smoke_checks(api: LocalApi) -> dict:
    database = api.json("/health/db", expected=503)
    require(database.get("database") == "not_configured", "Verification must use local in-memory storage.")
    _, docs = api.request("/docs")
    require(b"swagger" in docs.lower(), "Swagger HTML was not served.")
    for asset, marker in (("upload-client.js", b"RAWBerryUploads"), ("chat-summary.js", b"rawberry-chat-summary")):
        _, body = api.request("/static/" + asset)
        require(marker in body, f"Bundled {asset} is missing or invalid.")
    schema = api.json("/openapi.json")
    require("/chat" in schema.get("paths", {}), "OpenAPI is missing the chat route.")
    user = {"X-User-ID": "release-verification-" + uuid4().hex}
    conversation = api.json("/conversations", method="POST", headers=user, expected=201,
                            payload={"domain": "education", "title": "Standalone release verification"})
    conversation_id = conversation.get("id")
    require(bool(conversation_id), "Conversation creation returned no ID.")
    fact = "RAWBerry release verification. The verification code is ORBIT-7319. The assigned color is purple."
    files = [
        ("verification.txt", "text/plain", fact.encode()),
        ("verification.pdf", "application/pdf", make_pdf(fact)),
        ("verification.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", make_docx(fact)),
    ]
    media_type, body = multipart_files(files)
    _, raw_upload = api.request("/upload", method="POST", data=body,
                                headers={**user, "Content-Type": media_type}, expected=201)
    uploads = json.loads(raw_upload)
    require(isinstance(uploads, list) and len(uploads) == 3, "Bulk upload did not return three document records.")
    require(all(item.get("success") and item.get("chunk_count", 0) > 0 for item in uploads),
            "TXT, PDF, and DOCX must each produce extracted text chunks.")
    document_ids = {item.get("document_id") for item in uploads}
    listed = api.json("/upload?domain=education", headers=user)
    require(document_ids == {item.get("id") for item in listed}, "Uploaded files are absent from personal document listing.")
    headers, stream = api.request("/chat", method="POST", headers={**user, "Content-Type": "application/json"},
                                  data=json.dumps({"conversation_id": conversation_id,
                                                   "message": "For RAWBerry release verification, what is the verification code?"}).encode())
    require("text/event-stream" in next((value for key, value in headers.items() if key.lower() == "content-type"), ""),
            "Chat did not return the SSE content type.")
    events = parse_events(stream)
    statuses = [data.get("status") for kind, data in events if kind == "status"]
    require(statuses == ["received", "generating", "completed"], "Chat did not complete its expected SSE status sequence.")
    elapsed = [data.get("elapsed_ms") for _, data in events]
    require(all(isinstance(value, int) and not isinstance(value, bool) and value >= 0 for value in elapsed)
            and elapsed == sorted(elapsed), "SSE elapsed_ms values must be present, nonnegative, and monotonic.")
    completed = next(data["response"] for kind, data in events if kind == "status" and data.get("status") == "completed")
    reply = completed.get("reply", "")
    deltas = [data.get("delta", "") for kind, data in events if kind == "delta"]
    require(bool(deltas) and "".join(deltas) == reply, "Streamed deltas differ from the saved completed reply.")
    require("ORBIT-7319" in reply, "Chat did not use the uploaded verification text.")
    retrieved = completed.get("retrieved_sources", [])
    require(bool(retrieved) and all(source.get("document_id") in document_ids for source in retrieved),
            "Chat did not retrieve the uploaded personal documents.")
    messages = api.json(f"/conversations/{conversation_id}/messages", headers=user)
    require(len(messages) == 2 and messages[-1].get("content") == reply, "Completed chat was not saved in conversation history.")
    return {
        "health": "passed", "local_memory_mode": "passed", "swagger_html": "passed",
        "bundled_static_assets": "passed", "openapi": "passed",
        "uploads": [filename for filename, _, _ in files], "personal_listing": "passed",
        "conversation_creation": "passed", "chat_sse": "passed", "elapsed_ms": "passed",
        "retrieved_sources": len(retrieved), "saved_messages": len(messages),
        "chat_event_count": len(events), "chat_completed_elapsed_ms": elapsed[-1],
    }


def verify(archive: Path, report: dict) -> None:
    require(archive.is_file(), "ZIP archive does not exist.")
    digest = hashlib.sha256()
    with archive.open("rb") as content:
        for block in iter(lambda: content.read(1024 * 1024), b""):
            digest.update(block)
    report["artifact_sha256"] = digest.hexdigest()
    extraction = Path(tempfile.mkdtemp(prefix="rawberry-release-extracted-"))
    unrelated = Path(tempfile.mkdtemp(prefix="rawberry-release-working-"))
    report.update(extraction_path=str(extraction), working_directory=str(unrelated))
    extract_archive(archive, extraction)
    application = extraction / "RAWBerry"
    executable = application / ("RAWBerry.exe" if os.name == "nt" else "RAWBerry")
    require(executable.is_file(), "Archive must contain RAWBerry/RAWBerry.exe (or RAWBerry on other platforms).")
    require(any((application / name).is_file() for name in ("README.md", "README.txt")),
            "Extracted application is missing an offline README.")
    if os.name != "nt":
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    port = available_port()
    api = LocalApi(port)
    log_path = unrelated / "RAWBerry-verification.log"
    report["process_log"] = str(log_path)
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [str(executable), "--port", str(port)], cwd=unrelated, env=clean_environment(),
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            deadline = time.monotonic() + 45
            while True:
                require(process.poll() is None, "Executable exited before becoming healthy; inspect the retained process log.")
                remaining = deadline - time.monotonic()
                require(remaining > 0, "Executable did not become healthy within 45 seconds; inspect the retained process log.")
                try:
                    health = api.json("/health", expected=200, timeout=min(1, remaining))
                    if health.get("status") == "healthy":
                        break
                except (OSError, ValueError, VerificationError):
                    pass
                require(time.monotonic() < deadline, "Executable did not become healthy within 45 seconds; inspect the retained process log.")
                time.sleep(0.2)
            report["checks"] = smoke_checks(api)
        finally:
            # Only stop the process started above. Never kill by image name or port.
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            report["process_stopped"] = process.poll() is not None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="Standalone release ZIP to extract and verify.")
    parser.add_argument("--output-report", type=Path, help="Also save the verification JSON at this path.")
    arguments = parser.parse_args()
    report = {
        "archive": str(arguments.archive.resolve()), "status": "failed",
        "verified_at_utc": datetime.now(timezone.utc).isoformat(),
        "scope": "Fresh extraction and unrelated working directory on the current host; not a clean OS installation.",
    }
    try:
        verify(arguments.archive.resolve(), report)
        report["status"] = "passed"
    except VerificationError as error:
        report["error"] = str(error)
    except Exception as error:
        # Do not expose inherited credentials, HTTP bodies, or connection details.
        report["error"] = f"Verification failed with {type(error).__name__}; inspect the retained process log when available."
    rendered = json.dumps(report, indent=2, ensure_ascii=True)
    if arguments.output_report:
        arguments.output_report.parent.mkdir(parents=True, exist_ok=True)
        arguments.output_report.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
