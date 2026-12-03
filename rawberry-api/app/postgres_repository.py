"""PostgreSQL persistence behind the API storage boundary.

Connections are scoped to an operation; uploads use one transaction for the batch.
No DDL is run by the application. Apply rawberry-db/init/schema.sql and numbered migrations before startup.
"""
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any
from uuid import uuid4

from psycopg.types.json import Jsonb

from app.conversation import CONVERSATION_TTL_SECONDS, TURN_TIMEOUT_SECONDS, describe_exchange, messages_from_turns
from app.corpora import corpus_owner
from app.repository import ConversationBusy, ResourceNotFound, StorageError
from app.retrieval import embeddings as embedding_types
from app.retrieval.chunk_search import source_line_range
from app.retrieval.embeddings import (
    EMBEDDING_DIMENSIONS,
    EMBEDDING_MODEL,
    EmbeddingProvider,
    VertexEmbeddingProvider,
    validate_embedding,
)

REQUIRED_SCHEMA_VERSIONS = ('baseline_001', 'retrieval_metadata_002', 'answer_support_003')


class PostgresRepository:
    def __init__(self, database_url: str, embeddings: EmbeddingProvider | None = None) -> None:
        self._database_url = database_url
        self.embeddings = embeddings if embeddings is not None else VertexEmbeddingProvider()

    def _embed(self, text: str, *, query: bool = False) -> str:
        """Return a validated SQL parameter; provider details stay out of API errors."""
        try:
            vector = self.embeddings.embed_query(text) if query else self.embeddings.embed_document(text)
            validate_embedding(vector)
            # Pass vector text as a bound parameter; no Python pgvector adapter is required.
            return json.dumps(vector, allow_nan=False)
        except Exception as exc:
            raise StorageError("Embedding generation failed") from exc

    @contextmanager
    def _connection(self):
        import psycopg
        from psycopg.rows import dict_row

        try:
            with psycopg.connect(self._database_url, row_factory=dict_row, connect_timeout=5) as connection:
                yield connection
        except psycopg.Error as exc:
            raise StorageError("PostgreSQL operation failed") from exc

    def check_ready(self) -> None:
        with self._connection() as connection:
            for version in REQUIRED_SCHEMA_VERSIONS:
                row = connection.execute(
                    "SELECT 1 FROM schema_migration WHERE version = %s", (version,),
                ).fetchone()
                if row is None:
                    raise StorageError("Required database migration is missing")

    def check_database_connection(self) -> None:
        """Probe the configured database without reading application data."""
        with self._connection() as connection:
            connection.execute("SET LOCAL statement_timeout = '3s'")
            row = connection.execute("SELECT 1 AS connected").fetchone()
            if row is None or row['connected'] != 1:
                raise StorageError("Database connectivity check failed")


    def save_documents(self, user_id: str, documents: list[tuple[dict[str, Any], bytes, list[dict[str, Any]]]]) -> list[str]:
        """Atomically save original files, extracted chunks, and their embeddings.

        Files without extracted text (currently PDF/DOCX) remain pending. Return
        statuses in input order so the upload API reports actual indexing results.
        """
        # Generate all embeddings before writing any documents.
        vectors = []
        for _, _, chunks in documents:
            texts = [chunk['text'] for chunk in chunks]

            if isinstance(
                self.embeddings, embedding_types.VertexEmbeddingProvider
            ):
                try:
                    document_vectors = self.embeddings.embed_documents(texts)
                    vectors.append([
                        json.dumps(vector, allow_nan=False)
                        for vector in document_vectors
                    ])
                except Exception as exc:
                    raise StorageError("Embedding generation failed") from exc
            else:
                # Keep existing support for fake and custom embedding providers.
                with ThreadPoolExecutor(max_workers=8) as executor:
                    vectors.append(list(executor.map(self._embed, texts)))
        statuses = ['completed' if chunks else 'pending' for _, _, chunks in documents]
        with self._connection() as connection:
            for (document, content, chunks), embeddings, embedding_status in zip(documents, vectors, statuses, strict=True):
                row = connection.execute(
                    "INSERT INTO document(public_id, user_id, filename, file_type, size_bytes, "
                    "embedding_status, metadata, status_id, created_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, "
                    "(SELECT id FROM status WHERE status = 'uploaded'), CURRENT_DATE) RETURNING id",
                    (document['id'], user_id, document['filename'], document['file_type'],
                     document['size_bytes'], embedding_status, Jsonb(document.get('metadata', {}))),
                ).fetchone()
                internal_id = row['id']

                metadata = document.get('metadata', {})
                source = metadata.get('medical') or metadata.get('education') or {}

                for name in source.get('authors', []):
                    name = name.strip()
                    if not name:
                        continue

                    author = connection.execute(
                        "SELECT id FROM author WHERE name = %s ORDER BY id LIMIT 1",
                        (name,),
                    ).fetchone()

                    if author is None:
                        author = connection.execute(
                            "INSERT INTO author(name) VALUES (%s) RETURNING id",
                            (name,),
                        ).fetchone()

                    connection.execute(
                        "INSERT INTO document_author(document_id, author_id) "
                        "VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        (internal_id, author['id']),
                    )

                connection.execute(
                    "INSERT INTO document_content(document_id, content) VALUES (%s, %s)",
                    (internal_id, content),
                )
                for chunk, vector in zip(chunks, embeddings, strict=True):
                    saved_chunk = connection.execute(
                        "INSERT INTO chunk(doc_id, chunk_index, content, page_number, processing_status, created_at) "
                        "VALUES (%s, %s, %s, %s, %s, CURRENT_DATE) RETURNING id",
                        (internal_id, chunk['chunk_index'], chunk['text'], chunk.get('page_number'), 'completed'),
                    ).fetchone()
                    connection.execute(
                        "INSERT INTO embedding(chunk_id, vector, model, created_at) "
                        "VALUES (%s, %s::vector, %s, CURRENT_DATE)",
                        (saved_chunk['id'], vector, EMBEDDING_MODEL),
                    )
        # The connection context commits before the caller can report indexing success.
        return statuses

    def list_documents(self, user_id: str, domain: str | None = None) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return connection.execute(
                "SELECT d.public_id::text AS id, d.filename, d.file_type, d.size_bytes, d.user_id, "
                "d.embedding_status, d.metadata, (SELECT count(*) FROM chunk c WHERE c.doc_id = d.id) AS chunk_count "
                "FROM document d WHERE d.user_id = %s AND d.public_id IS NOT NULL "
                "AND (%s::text IS NULL OR d.metadata->>'domain' = %s) ORDER BY d.uploaded_at, d.id",
                (user_id, domain, domain),
            ).fetchall()

    def get_document_content(self, user_id: str, document_id: str) -> bytes:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT c.content FROM document_content c JOIN document d ON d.id = c.document_id "
                "WHERE d.user_id = %s AND d.public_id::text = %s", (user_id, document_id),
            ).fetchone()
            if row is None:
                raise ResourceNotFound()
            return bytes(row['content'])

    def list_chunks(self, user_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return connection.execute(
                "SELECT d.public_id::text AS document_id, c.chunk_index, c.page_number, "
                "c.content AS text, c.processing_status AS status "
                "FROM chunk c JOIN document d ON d.id = c.doc_id "
                "WHERE d.user_id = %s AND d.public_id IS NOT NULL ORDER BY d.uploaded_at, d.id, c.chunk_index", (user_id,)
            ).fetchall()

    def search_chat_chunks(self, user_id, query, domain, limit=3):
        """Search the shared corpus and personal uploads with one query vector."""
        if not user_id or not query.strip() or limit <= 0:
            return []

        owner = corpus_owner(domain)
        vector = self._embed(query, query=True)

        corpus_chunks = self._search_chunks_with_vector(
            owner, vector, limit
        )
        personal_chunks = self._search_chunks_with_vector(
            user_id, vector, limit, domain
        )

        chunks = corpus_chunks + personal_chunks
        chunks.sort(key=lambda chunk: chunk['similarity'], reverse=True)
        return chunks[:limit]

    def _search_chunks_with_vector(self, user_id, vector, limit=3, domain=None):
        """Search using an already-generated query vector."""
        with self._connection() as connection:
            # CASE prevents pgvector from comparing legacy embeddings with incompatible dimensions.
            # Owner filtering happens in SQL; other users' chunk content never enters the application.
            # Cosine distance < 1 keeps positive matches, matching the local retrieval contract.
            matches = connection.execute(
                "WITH matches AS ("
                "SELECT d.public_id::text AS document_id, c.chunk_index, c.page_number, "
                "c.content AS text, c.processing_status AS status, c.id AS chunk_id, c.doc_id, "
                "d.filename, d.metadata AS document_metadata, "
                "CASE WHEN vector_dims(e.vector) = %s THEN e.vector <=> %s::vector END AS distance "
                "FROM embedding e JOIN chunk c ON c.id = e.chunk_id "
                "JOIN document d ON d.id = c.doc_id "
                "WHERE d.user_id = %s AND d.public_id IS NOT NULL AND e.model = %s "
                "AND (%s::text IS NULL OR d.metadata->>'domain' = %s)) "
                "SELECT document_id, filename, chunk_index, page_number, text, status, document_metadata, "
                "LEAST(1.0, 1.0 - distance) AS similarity, NOT EXISTS ("
                "SELECT 1 FROM chunk previous WHERE previous.doc_id = m.doc_id "
                "AND previous.page_number IS NOT DISTINCT FROM m.page_number "
                "AND previous.chunk_index < m.chunk_index) AS starts_page "
                "FROM matches m WHERE distance < 1.0 ORDER BY distance, chunk_id LIMIT %s",
                (EMBEDDING_DIMENSIONS, vector, user_id, EMBEDDING_MODEL, domain, domain, limit),
            ).fetchall()
        for chunk in matches:
            metadata = chunk.pop('document_metadata', {}) or {}
            source = metadata.get('medical') or metadata.get('education') or {}
            chunk.update(authors=source.get('authors', []), **source_line_range(chunk, metadata))
        return matches

    def get_system_prompt(self, user_id: str) -> str:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT system_prompt FROM user_preference WHERE user_id = %s", (user_id,),
            ).fetchone()
            return row['system_prompt'] if row else ''

    def set_system_prompt(self, user_id: str, prompt: str) -> None:
        with self._connection() as connection:
            if prompt:
                connection.execute(
                    "INSERT INTO user_preference(user_id, system_prompt) VALUES (%s, %s) "
                    "ON CONFLICT(user_id) DO UPDATE SET system_prompt = EXCLUDED.system_prompt", (user_id, prompt),
                )
            else:
                connection.execute("DELETE FROM user_preference WHERE user_id = %s", (user_id,))

    def create_conversation(self, user_id: str, title: str, domain: str = "education") -> dict[str, Any]:
        with self._connection() as connection:
            return connection.execute(
                "INSERT INTO chat_session(public_id, user_id, title, domain, created_at) "
                "VALUES (%s, %s, %s, %s, CURRENT_DATE) RETURNING public_id::text AS id, user_id, title, domain, description, "
                "created_ts AS created_at, updated_ts AS updated_at", (str(uuid4()), user_id, title, domain),
            ).fetchone()

    def list_conversations(self, user_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return connection.execute(
                "SELECT public_id::text AS id, user_id, title, domain, description, created_ts AS created_at, updated_ts AS updated_at "
                "FROM chat_session WHERE user_id = %s AND public_id IS NOT NULL "
                "AND updated_ts > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second') ORDER BY created_ts, id",
                (user_id, CONVERSATION_TTL_SECONDS),
            ).fetchall()

    def delete_conversation(self, user_id: str, conversation_id: str) -> None:
        with self._connection() as connection:
            session_id = self._owned_conversation(connection, user_id, conversation_id)
            # Foreign keys cascade to turns, legacy messages/citations, and
            # sharing access. The row lock serializes deletion with turn writes.
            connection.execute('DELETE FROM chat_session WHERE id = %s', (session_id,))

    @staticmethod
    def _owned_conversation(connection, user_id: str, conversation_id: str):
        row = connection.execute(
            "SELECT id FROM chat_session WHERE user_id = %s AND public_id::text = %s "
            "AND updated_ts > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second') FOR UPDATE",
            (user_id, conversation_id, CONVERSATION_TTL_SECONDS),
        ).fetchone()
        if row is None:
            raise ResourceNotFound()
        return row['id']

    def list_messages(self, user_id: str, conversation_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            session_id = self._owned_conversation(connection, user_id, conversation_id)
            turns = connection.execute(
                "SELECT id::text AS id, prompt, reply, status, created_at, completed_at, "
                "retrieval_match_percent, sources, answer_support "
                "FROM chat_turn WHERE session_id = %s ORDER BY ordinal", (session_id,),
            ).fetchall()
            return messages_from_turns(turns)
    

    _TIMELINE_TURNS_SQL = (
        "SELECT id::text AS turn_id, ordinal, status, created_at, completed_at, "
        "left(prompt, 200) AS prompt_preview, left(reply, 300) AS reply_preview "
        "FROM chat_turn WHERE session_id = %s AND ordinal > %s "
        "ORDER BY ordinal LIMIT %s"
    )

    @classmethod
    def _build_timeline(cls, connection, conversation: dict[str, Any],
                        limit: int, after_ordinal: int) -> dict[str, Any]:
        """Return one page of ordered timeline events for a conversation row."""
        session_id = conversation.pop('session_id')
        # Fetch one extra row to learn whether another page exists.
        turns = connection.execute(
            cls._TIMELINE_TURNS_SQL, (session_id, after_ordinal, limit + 1),
        ).fetchall()
        has_more = len(turns) > limit
        turns = turns[:limit]

        events = []
        if after_ordinal == 0:
            events.append({'type': 'session_created', 'occurred_at': conversation['created_at']})
        for turn in turns:
            events.append({
                'type': 'turn',
                'occurred_at': turn['created_at'],
                'turn_id': turn['turn_id'],
                'ordinal': turn['ordinal'],
                'status': turn['status'],
                'prompt_preview': turn['prompt_preview'],
                'reply_preview': turn['reply_preview'],
                'completed_at': turn['completed_at'],
            })
        return {**conversation, 'events': events, 'has_more': has_more,
                'next_after_ordinal': turns[-1]['ordinal'] if has_more else None}

    def get_conversation_timeline(self, user_id: str, conversation_id: str,
                                  limit: int = 50, after_ordinal: int = 0) -> dict[str, Any]:
        with self._connection() as connection:
            # No FOR UPDATE: reading a timeline shouldn't block an in-progress chat turn.
            conversation = connection.execute(
                "SELECT id AS session_id, public_id::text AS id, title, domain, description, "
                "created_ts AS created_at, updated_ts AS updated_at FROM chat_session "
                "WHERE user_id = %s AND public_id::text = %s "
                "AND updated_ts > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second')",
                (user_id, conversation_id, CONVERSATION_TTL_SECONDS),
            ).fetchone()
            if conversation is None:
                raise ResourceNotFound()
            return self._build_timeline(connection, conversation, limit, after_ordinal)

    def get_shared_timeline(self, user_id: str, conversation_id: str,
                            limit: int = 50, after_ordinal: int = 0) -> dict[str, Any]:
        with self._connection() as connection:
            # Same 404 for never shared, revoked, or expired, like get_shared_conversation.
            conversation = connection.execute(
                "SELECT s.id AS session_id, s.public_id::text AS id, s.title, s.domain, s.description, "
                "s.created_ts AS created_at, s.updated_ts AS updated_at "
                "FROM chat_session_access a JOIN chat_session s ON s.id = a.session_id "
                "WHERE a.user_id = %s AND NOT a.is_deleted AND s.public_id::text = %s "
                "AND s.updated_ts > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second')",
                (user_id, conversation_id, CONVERSATION_TTL_SECONDS),
            ).fetchone()
            if conversation is None:
                raise ResourceNotFound()
            return self._build_timeline(connection, conversation, limit, after_ordinal)

    def start_turn(self, user_id: str, conversation_id: str, message: str) -> dict[str, Any]:
        with self._connection() as connection:
            session_id = self._owned_conversation(connection, user_id, conversation_id)
            connection.execute(
                "UPDATE chat_turn SET status = 'failed', completed_at = CURRENT_TIMESTAMP "
                "WHERE session_id = %s AND status = 'pending' "
                "AND created_at <= CURRENT_TIMESTAMP - (%s * INTERVAL '1 second')",
                (session_id, TURN_TIMEOUT_SECONDS),
            )
            if connection.execute(
                "SELECT 1 FROM chat_turn WHERE session_id = %s AND status = 'pending'", (session_id,),
            ).fetchone():
                raise ConversationBusy()
            ordinal = connection.execute(
                "UPDATE chat_session SET next_turn = next_turn + 1, updated_ts = CURRENT_TIMESTAMP "
                "WHERE id = %s RETURNING next_turn", (session_id,),
            ).fetchone()['next_turn']
            history = connection.execute(
                "SELECT prompt, reply FROM chat_turn WHERE session_id = %s AND status = 'completed' "
                "ORDER BY ordinal DESC LIMIT 10", (session_id,),
            ).fetchall()
            turn = connection.execute(
                "INSERT INTO chat_turn(id, session_id, ordinal, prompt, status) "
                "VALUES (%s, %s, %s, %s, 'pending') "
                "RETURNING id::text AS id, prompt, reply, status, created_at, completed_at",
                (str(uuid4()), session_id, ordinal, message),
            ).fetchone()
            domain = connection.execute(
                'SELECT domain FROM chat_session WHERE id = %s', (session_id,),
            ).fetchone()['domain']
            return {**turn, 'history': list(reversed(history)), 'domain': domain}

    def finish_turn(self, user_id: str, conversation_id: str, turn_id: str, reply: str | None,
                    sources: list[dict[str, Any]] | None = None, *, retrieval_match_percent: int | None = None,
                    answer_support: dict[str, Any] | None = None) -> None:
        with self._connection() as connection:
            session_id = self._owned_conversation(connection, user_id, conversation_id)
            result = connection.execute(
                "UPDATE chat_turn SET reply = %s, status = %s, completed_at = CURRENT_TIMESTAMP, "
                "retrieval_match_percent = %s, sources = %s, answer_support = %s "
                "WHERE session_id = %s AND id::text = %s AND status = 'pending' RETURNING id, prompt",
                (reply, 'completed' if reply is not None else 'failed',
                 retrieval_match_percent if reply is not None else None,
                 Jsonb((sources or []) if reply is not None else []),
                 Jsonb(answer_support) if reply is not None and answer_support is not None else None,
                 session_id, turn_id),
            ).fetchone()
            if result is None:
                raise ConversationBusy()
            description = describe_exchange(result['prompt'], reply) if reply is not None else None
            connection.execute("UPDATE chat_session SET updated_ts = CURRENT_TIMESTAMP, "
                               "description = COALESCE(description, %s) WHERE id = %s", (description, session_id))

    def purge_expired_conversations(self, batch_size: int = 500) -> int:
        """Delete one locked batch atomically; never delete documents or preferences.

        Skip sessions locked by API requests or another cleanup worker. A recent
        pending turn is protected; abandoned turns cannot prevent cleanup forever.
        Legacy sessions without API public IDs are outside this retention policy.
        """
        if batch_size <= 0:
            raise ValueError('batch_size must be positive')
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT s.id FROM chat_session s WHERE s.public_id IS NOT NULL "
                "AND s.updated_ts <= CURRENT_TIMESTAMP - (%s * INTERVAL '1 second') "
                "AND NOT EXISTS (SELECT 1 FROM chat_turn t WHERE t.session_id = s.id "
                "AND t.status = 'pending' AND t.created_at > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second')) "
                "ORDER BY s.updated_ts, s.id LIMIT %s FOR UPDATE OF s SKIP LOCKED",
                (CONVERSATION_TTL_SECONDS, TURN_TIMEOUT_SECONDS, batch_size),
            ).fetchall()
            ids = [row['id'] for row in rows]
            if not ids:
                return 0
            # Delete in FK order, including legacy children attached to API sessions.
            connection.execute("DELETE FROM citation WHERE message_id IN "
                               "(SELECT id FROM message WHERE session_id = ANY(%s))", (ids,))
            connection.execute("DELETE FROM message WHERE session_id = ANY(%s)", (ids,))
            connection.execute("DELETE FROM chat_session_access WHERE session_id = ANY(%s)", (ids,))
            connection.execute("DELETE FROM chat_turn WHERE session_id = ANY(%s)", (ids,))
            connection.execute("DELETE FROM chat_session WHERE id = ANY(%s)", (ids,))
            return len(ids)

    def set_conversation_shares(self, user_id: str, conversation_id: str, recipient_ids: list[str]) -> list[str]:
        with self._connection() as connection:
            session_id = self._owned_conversation(connection, user_id, conversation_id)
            # update shared list, revoke anyone no longer listed
            connection.execute(
                "UPDATE chat_session_access SET is_deleted = TRUE "
                "WHERE session_id = %s AND NOT (user_id = ANY(%s))", (session_id, recipient_ids),
                )
            #If the share already existed but had previously been marked as deleted/revoked, reactivate it.
            connection.execute(
                "INSERT INTO chat_session_access(user_id, session_id) "
                "SELECT DISTINCT unnest(%s::text[]), %s "
                "ON CONFLICT(user_id, session_id) DO UPDATE SET is_deleted = FALSE", (recipient_ids, session_id),
            )
            return sorted(set(recipient_ids))

    def list_conversation_shares(self, user_id: str, conversation_id: str) -> list[str]:
        with self._connection() as connection:
            session_id = self._owned_conversation(connection, user_id, conversation_id)
            rows = connection.execute(
                "SELECT user_id FROM chat_session_access WHERE session_id = %s AND NOT is_deleted "
                "ORDER BY user_id", (session_id,),
            ).fetchall()
            return [row['user_id'] for row in rows]

    def list_shared_conversations(self, user_id: str) -> list[dict[str, Any]]:
        with self._connection() as connection:
            return connection.execute(
                "SELECT s.public_id::text AS id, s.user_id, s.title, s.domain, s.description, "
                "s.created_ts AS created_at, s.updated_ts AS updated_at "
                "FROM chat_session_access a JOIN chat_session s ON s.id = a.session_id "
                "WHERE a.user_id = %s AND NOT a.is_deleted "
                "AND s.updated_ts > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second') "
                "ORDER BY s.updated_ts DESC, s.id",
                (user_id, CONVERSATION_TTL_SECONDS),
            ).fetchall()

    def get_shared_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        with self._connection() as connection:
            # No FOR UPDATE: viewers only read, and they shouldn't block the owner's chat.
            conversation = connection.execute(
                "SELECT s.id AS session_id, s.public_id::text AS id, s.user_id, s.title, s.domain, "
                "s.description, s.created_ts AS created_at, s.updated_ts AS updated_at "
                "FROM chat_session_access a JOIN chat_session s ON s.id = a.session_id "
                "WHERE a.user_id = %s AND NOT a.is_deleted AND s.public_id::text = %s "
                "AND s.updated_ts > CURRENT_TIMESTAMP - (%s * INTERVAL '1 second')",
                (user_id, conversation_id, CONVERSATION_TTL_SECONDS),
            ).fetchone()
            if conversation is None:
                raise ResourceNotFound()
            turns = connection.execute(
                "SELECT id::text AS id, prompt, reply, status, created_at, completed_at, "
                "retrieval_match_percent, sources, answer_support "
                "FROM chat_turn WHERE session_id = %s ORDER BY ordinal", (conversation.pop('session_id'),),
            ).fetchall()
            return {'conversation': conversation, 'messages': messages_from_turns(turns)}
