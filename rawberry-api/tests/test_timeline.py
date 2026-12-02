"""FR-08 timeline tests: ordering, previews, access control, and pagination.

Every test runs against the in-memory store. The same tests also run against
PostgreSQL when TEST_DATABASE_URL points at a database created from
rawberry-db/init/schema.sql. Never point it at production: tests write rows
(they clean up the conversations they create).

    TEST_DATABASE_URL=postgresql://user:pass@localhost:5433/rawberry_test pytest tests/test_timeline.py
"""
import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.conversation import CONVERSATION_TTL_SECONDS
from app.repository import ResourceNotFound
from app.store import InMemoryStore

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")


class _NoEmbeddings:
    """Timeline tests never embed text; this avoids needing Vertex credentials."""

    def embed_query(self, text):
        raise AssertionError("embeddings are not used by timeline tests")

    def embed_document(self, text):
        raise AssertionError("embeddings are not used by timeline tests")


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------

@pytest.fixture(params=[
    "memory",
    pytest.param("postgres", marks=pytest.mark.skipif(
        not TEST_DATABASE_URL, reason="TEST_DATABASE_URL not set")),
])
def store(request):
    if request.param == "memory":
        return InMemoryStore()
    pytest.importorskip("psycopg")
    from app.postgres_repository import PostgresRepository
    return PostgresRepository(TEST_DATABASE_URL, embeddings=_NoEmbeddings())


@pytest.fixture
def client(store):
    # Not used as a context manager, so the lifespan (Gemini/DB startup checks) is skipped.
    return TestClient(create_app(store))


@pytest.fixture
def ids():
    # Unique per test so PostgreSQL runs never collide with leftover rows.
    suffix = uuid.uuid4().hex[:8]
    return {"owner": f"owner-{suffix}", "friend": f"friend-{suffix}", "stranger": f"stranger-{suffix}"}


@pytest.fixture
def make_conversation(store, ids):
    created = []

    def _make(turns=()):
        conversation = store.create_conversation(ids["owner"], "Timeline test", "education")
        created.append(conversation["id"])
        for prompt, reply in turns:
            turn = store.start_turn(ids["owner"], conversation["id"], prompt)
            store.finish_turn(ids["owner"], conversation["id"], turn["id"], reply)
        return conversation["id"]

    yield _make

    for conversation_id in created:
        try:
            store.delete_conversation(ids["owner"], conversation_id)
        except ResourceNotFound:
            pass


def _turns(count):
    return [(f"Question {n}", f"Answer {n}") for n in range(1, count + 1)]


def owner_timeline(client, conversation_id, user, **params):
    return client.get(f"/conversations/{conversation_id}/timeline",
                      headers={"X-User-ID": user}, params=params)


def shared_timeline(client, conversation_id, user, **params):
    return client.get(f"/shared/{conversation_id}/timeline",
                      headers={"X-User-ID": user}, params=params)


# ----------------------------------------------------------------------
# Ordering
# ----------------------------------------------------------------------

def test_events_start_with_session_created_then_turns_by_ordinal(client, make_conversation, ids):
    conversation_id = make_conversation(_turns(3))

    response = owner_timeline(client, conversation_id, ids["owner"])

    assert response.status_code == 200
    body = response.json()
    events = body["events"]
    assert [e["type"] for e in events] == ["session_created", "turn", "turn", "turn"]
    assert [e["ordinal"] for e in events[1:]] == [1, 2, 3]
    assert [e["prompt_preview"] for e in events[1:]] == ["Question 1", "Question 2", "Question 3"]
    assert all(e["status"] == "completed" for e in events[1:])

    times = [datetime.fromisoformat(e["occurred_at"]) for e in events]
    assert times == sorted(times)
    assert body["id"] == conversation_id
    assert body["description"] is not None  # filled in from the first completed exchange


def test_empty_conversation_has_only_session_created(client, make_conversation, ids):
    conversation_id = make_conversation()

    body = owner_timeline(client, conversation_id, ids["owner"]).json()

    assert [e["type"] for e in body["events"]] == ["session_created"]
    assert body["has_more"] is False
    assert body["next_after_ordinal"] is None


# ----------------------------------------------------------------------
# Previews
# ----------------------------------------------------------------------

def test_previews_truncate_at_200_and_300_characters(client, make_conversation, ids):
    conversation_id = make_conversation([("p" * 250, "r" * 400), ("short question", "short answer")])

    turns = owner_timeline(client, conversation_id, ids["owner"]).json()["events"][1:]

    assert turns[0]["prompt_preview"] == "p" * 200
    assert turns[0]["reply_preview"] == "r" * 300
    assert turns[1]["prompt_preview"] == "short question"
    assert turns[1]["reply_preview"] == "short answer"


def test_previews_at_exact_limits_are_unchanged(client, make_conversation, ids):
    conversation_id = make_conversation([("q" * 200, "a" * 300)])

    turn = owner_timeline(client, conversation_id, ids["owner"]).json()["events"][1]

    assert turn["prompt_preview"] == "q" * 200
    assert turn["reply_preview"] == "a" * 300


def test_failed_turn_has_no_reply_preview(client, store, make_conversation, ids):
    conversation_id = make_conversation()
    turn = store.start_turn(ids["owner"], conversation_id, "This one fails")
    store.finish_turn(ids["owner"], conversation_id, turn["id"], None)

    event = owner_timeline(client, conversation_id, ids["owner"]).json()["events"][1]

    assert event["status"] == "failed"
    assert event["prompt_preview"] == "This one fails"
    assert event["reply_preview"] is None
    assert event["completed_at"] is not None


@pytest.mark.parametrize('reply', ['Finished answer', None])
def test_pending_turn_refreshes_after_completion_or_failure(client, store, make_conversation, ids, reply):
    conversation_id = make_conversation(_turns(1))
    store.set_conversation_shares(ids['owner'], conversation_id, [ids['friend']])
    turn = store.start_turn(ids['owner'], conversation_id, 'Still generating')

    def read_events():
        owner = owner_timeline(client, conversation_id, ids['owner'], after_ordinal=1)
        shared = shared_timeline(client, conversation_id, ids['friend'], after_ordinal=1)
        assert owner.status_code == shared.status_code == 200
        assert owner.json()['events'] == shared.json()['events']
        events = owner.json()['events']
        assert len(events) == 1
        event = events[0]
        assert event['turn_id'] == turn['id']
        assert event['ordinal'] == 2
        assert event['prompt_preview'] == 'Still generating'
        return event

    pending = read_events()
    assert pending['status'] == 'pending'
    assert pending['reply_preview'] is None
    assert pending['completed_at'] is None
    # Reading a pending turn neither completes it nor releases its reservation.
    assert read_events() == pending

    store.finish_turn(ids['owner'], conversation_id, turn['id'], reply)
    refreshed = read_events()
    assert refreshed['status'] == ('completed' if reply is not None else 'failed')
    assert refreshed['reply_preview'] == reply
    assert refreshed['completed_at'] is not None


@pytest.mark.parametrize('expired', [False, True])
def test_owner_and_shared_timeline_enforce_inactivity_without_refreshing_it(
        client, store, make_conversation, ids, expired):
    conversation_id = make_conversation(_turns(1))
    store.set_conversation_shares(ids['owner'], conversation_id, [ids['friend']])
    # Test either side of the configured TTL without sleeps or a hard-coded retention period.
    age = timedelta(seconds=CONVERSATION_TTL_SECONDS) + timedelta(hours=1 if expired else -1)
    if isinstance(store, InMemoryStore):
        original = store._conversations[conversation_id]['updated_at']
        last_activity = store._now() - age
        store._conversations[conversation_id]['updated_at'] = last_activity
    else:
        with store._connection() as connection:
            original = connection.execute(
                'SELECT updated_ts FROM chat_session WHERE public_id = %s',
                (conversation_id,),
            ).fetchone()['updated_ts']
            last_activity = datetime.now(timezone.utc) - age
            connection.execute('UPDATE chat_session SET updated_ts = %s WHERE public_id = %s',
                               (last_activity, conversation_id))
    try:
        for after_ordinal in [0, 1]:
            for response in [owner_timeline(client, conversation_id, ids['owner'], after_ordinal=after_ordinal),
                             shared_timeline(client, conversation_id, ids['friend'], after_ordinal=after_ordinal)]:
                assert response.status_code == (404 if expired else 200)
                if expired:
                    assert response.json()['error_code'] == 'NOT_FOUND'
        if isinstance(store, InMemoryStore):
            assert store._conversations[conversation_id]['updated_at'] == last_activity
        else:
            with store._connection() as connection:
                assert connection.execute(
                    'SELECT updated_ts FROM chat_session WHERE public_id = %s',
                    (conversation_id,),
                ).fetchone()['updated_ts'] == last_activity
    finally:
        # Restore activity so the existing fixture can delete the expired test conversation.
        if isinstance(store, InMemoryStore):
            store._conversations[conversation_id]['updated_at'] = original
        else:
            with store._connection() as connection:
                connection.execute('UPDATE chat_session SET updated_ts = %s WHERE public_id = %s',
                                   (original, conversation_id))


# ----------------------------------------------------------------------
# Owner isolation
# ----------------------------------------------------------------------

def test_other_users_cannot_read_owner_timeline(client, make_conversation, ids):
    conversation_id = make_conversation(_turns(1))

    assert owner_timeline(client, conversation_id, ids["owner"]).status_code == 200
    assert owner_timeline(client, conversation_id, ids["stranger"]).status_code == 404


def test_unknown_conversation_returns_404(client, ids):
    assert owner_timeline(client, str(uuid.uuid4()), ids["owner"]).status_code == 404


def test_missing_user_header_is_rejected(client, make_conversation):
    conversation_id = make_conversation()

    response = client.get(f"/conversations/{conversation_id}/timeline")

    assert response.status_code in (400, 401, 422)


# ----------------------------------------------------------------------
# Shared access and revocation
# ----------------------------------------------------------------------

def test_shared_access_and_revocation(client, store, make_conversation, ids):
    conversation_id = make_conversation(_turns(2))
    owner, friend, stranger = ids["owner"], ids["friend"], ids["stranger"]

    # Not shared yet.
    assert shared_timeline(client, conversation_id, friend).status_code == 404

    store.set_conversation_shares(owner, conversation_id, [friend])

    shared = shared_timeline(client, conversation_id, friend)
    assert shared.status_code == 200
    assert shared.json()["events"] == owner_timeline(client, conversation_id, owner).json()["events"]

    # Sharing grants read access through /shared only.
    assert owner_timeline(client, conversation_id, friend).status_code == 404
    # The owner reads through /conversations, not /shared.
    assert shared_timeline(client, conversation_id, owner).status_code == 404
    # People who were not granted access still get 404.
    assert shared_timeline(client, conversation_id, stranger).status_code == 404

    # Revoking removes access.
    store.set_conversation_shares(owner, conversation_id, [])
    assert shared_timeline(client, conversation_id, friend).status_code == 404


def test_reshare_after_revocation_restores_access(client, store, make_conversation, ids):
    conversation_id = make_conversation(_turns(1))
    owner, friend = ids["owner"], ids["friend"]

    store.set_conversation_shares(owner, conversation_id, [friend])
    store.set_conversation_shares(owner, conversation_id, [])
    store.set_conversation_shares(owner, conversation_id, [friend])

    assert shared_timeline(client, conversation_id, friend).status_code == 200


# ----------------------------------------------------------------------
# Pagination
# ----------------------------------------------------------------------

def test_pagination_walks_all_turns_in_bounded_pages(client, make_conversation, ids):
    conversation_id = make_conversation(_turns(5))
    owner = ids["owner"]

    page1 = owner_timeline(client, conversation_id, owner, limit=2).json()
    assert [e["type"] for e in page1["events"]] == ["session_created", "turn", "turn"]
    assert [e["ordinal"] for e in page1["events"][1:]] == [1, 2]
    assert page1["has_more"] is True
    assert page1["next_after_ordinal"] == 2

    page2 = owner_timeline(client, conversation_id, owner, limit=2,
                           after_ordinal=page1["next_after_ordinal"]).json()
    assert [e["type"] for e in page2["events"]] == ["turn", "turn"]  # session_created only on page 1
    assert [e["ordinal"] for e in page2["events"]] == [3, 4]
    assert page2["has_more"] is True
    assert page2["next_after_ordinal"] == 4

    page3 = owner_timeline(client, conversation_id, owner, limit=2,
                           after_ordinal=page2["next_after_ordinal"]).json()
    assert [e["ordinal"] for e in page3["events"]] == [5]
    assert page3["has_more"] is False
    assert page3["next_after_ordinal"] is None


def test_pagination_exact_page_boundary_reports_no_more(client, make_conversation, ids):
    conversation_id = make_conversation(_turns(4))
    owner = ids["owner"]

    page1 = owner_timeline(client, conversation_id, owner, limit=2).json()
    page2 = owner_timeline(client, conversation_id, owner, limit=2,
                           after_ordinal=page1["next_after_ordinal"]).json()

    assert [e["ordinal"] for e in page2["events"]] == [3, 4]
    assert page2["has_more"] is False
    assert page2["next_after_ordinal"] is None


def test_default_page_returns_short_conversation_in_one_page(client, make_conversation, ids):
    conversation_id = make_conversation(_turns(3))

    body = owner_timeline(client, conversation_id, ids["owner"]).json()

    assert len(body["events"]) == 4
    assert body["has_more"] is False
    assert body["next_after_ordinal"] is None


def test_after_last_ordinal_returns_empty_page(client, make_conversation, ids):
    conversation_id = make_conversation(_turns(2))

    body = owner_timeline(client, conversation_id, ids["owner"], after_ordinal=2).json()

    assert body["events"] == []
    assert body["has_more"] is False


def test_shared_timeline_is_paginated(client, store, make_conversation, ids):
    conversation_id = make_conversation(_turns(3))
    store.set_conversation_shares(ids["owner"], conversation_id, [ids["friend"]])

    body = shared_timeline(client, conversation_id, ids["friend"], limit=1, after_ordinal=1).json()

    assert [e["ordinal"] for e in body["events"]] == [2]
    assert body["has_more"] is True
    assert body["next_after_ordinal"] == 2


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 201}, {"after_ordinal": -1}])
def test_invalid_pagination_parameters_are_rejected(client, make_conversation, ids, params):
    conversation_id = make_conversation()

    assert owner_timeline(client, conversation_id, ids["owner"], **params).status_code == 422
