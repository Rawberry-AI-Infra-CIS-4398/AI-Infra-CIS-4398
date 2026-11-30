from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.routes import get_chat_service
from app.main import create_app
from app.services.chat_service import ChatService
from app.store import InMemoryStore


def test_shared_corpora_and_private_conversations(monkeypatch):
    monkeypatch.setenv("DEVELOPER_UPLOAD_API_KEY", "dev-secret")
    store = InMemoryStore()
    app = create_app(store=store)
    llm = MagicMock()
    llm.stream_reply.side_effect = lambda *args, **kwargs: iter(["answer"])
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm)
    with TestClient(app) as client:
        for path, text in [("/uploadmedical", b"gamma medical-source"),
                           ("/uploadedu", b"gamma education-source")]:
            files = [("files", ("source.txt", text, "text/plain"))]
            assert client.post(path, files=files).status_code == 403
            assert client.post(path, files=files, headers={"X-User-ID": "alice"}).status_code == 403
            assert client.post(path, files=files, headers={"X-Developer-Key": "bad"}).status_code == 403
            assert client.post(path, files=files, headers={"X-Developer-Key": "dev-secret"}).status_code == 201
            assert client.get(path).status_code == 200
            for user in ["alice", "bob"]:
                assert len(client.get(path, headers={"X-User-ID": user}).json()) == 1
        for domain in ["medical", "education"]:
            for user in ["alice", "bob"]:
                headers = {"X-User-ID": user}
                created = client.post("/conversations", headers=headers, json={"domain": domain})
                assert created.status_code == 201
                assert created.json()["domain"] == domain
                identifier = created.json()["id"]
                body = {"conversation_id": identifier, "message": "gamma"}
                path = "/chat"
                assert client.post(path, headers=headers, json=body).status_code == 200
                prompt = llm.stream_reply.call_args.args[0]
                assert domain + "-source" in prompt
                other = "education" if domain == "medical" else "medical"
                assert other + "-source" not in prompt
                assert client.post(path, headers={"X-User-ID": "other"}, json=body).status_code == 404
                assert client.post(path, headers=headers, json={**body, "domain": other}).status_code == 422
        assert client.post("/conversations", headers={"X-User-ID": "alice"}, json={"domain": "unknown"}).status_code == 422
        assert client.post("/conversations", headers={"X-User-ID": "corpus:medical"}, json={"domain": "medical"}).status_code == 422
        # User uploads exist but, like every user endpoint, require X-User-ID.
        assert client.post("/upload").status_code == 422
        assert client.get("/upload").status_code == 422


def test_user_uploads_are_private_and_domain_scoped():
    store = InMemoryStore()
    app = create_app(store=store)
    llm = MagicMock()
    llm.stream_reply.side_effect = lambda *args, **kwargs: iter(["answer"])
    app.dependency_overrides[get_chat_service] = lambda: ChatService(store, llm_client=llm)
    with TestClient(app) as client:
        alice = {"X-User-ID": "alice"}
        assert client.get('/upload', headers=alice).status_code == 422
        assert client.get('/upload', headers=alice, params={'domain': 'unknown'}).status_code == 422
        assert client.get('/documents', headers=alice).status_code == 404
        files = [("files", ("notes.txt", b"gamma alice-medical-upload", "text/plain"))]
        assert client.post("/upload", headers=alice, files=files).status_code == 422
        assert client.post("/upload", headers=alice, files=files, data={"domain": "unknown"}).status_code == 422
        assert client.post("/upload", headers=alice, files=files, data={"domain": "medical"}).status_code == 201
        assert len(client.get("/upload", headers=alice, params={"domain": "medical"}).json()) == 1
        assert client.get("/upload", headers=alice, params={"domain": "education"}).json() == []
        assert client.get("/upload", headers={"X-User-ID": "bob"}, params={"domain": "medical"}).json() == []
        assert client.get("/uploadmedical", headers=alice).json() == []
        for user, domain, visible in [("alice", "medical", True), ("alice", "education", False),
                                      ("bob", "medical", False)]:
            headers = {"X-User-ID": user}
            identifier = client.post("/conversations", headers=headers, json={"domain": domain}).json()["id"]
            body = {"conversation_id": identifier, "message": "gamma"}
            llm.reset_mock()
            response = client.post("/chat", headers=headers, json=body)
            assert response.status_code == 200
            if visible:
                llm.stream_reply.assert_called_once()
                assert "alice-medical-upload" in llm.stream_reply.call_args.args[0]
            else:
                llm.stream_reply.assert_not_called()
                assert (
                    "There is not enough context in the seeded database "
                    "and available documents to answer this question."
                ) in response.text


def test_uploads_disabled_without_key(monkeypatch):
    monkeypatch.delenv("DEVELOPER_UPLOAD_API_KEY", raising=False)
    with TestClient(create_app(store=InMemoryStore())) as client:
        assert client.post("/uploadedu", files={"files": ("a.txt", b"hello")}).status_code == 503
