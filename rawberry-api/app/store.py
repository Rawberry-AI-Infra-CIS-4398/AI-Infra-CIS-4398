"""User-scoped temporary repository for development and isolated tests."""
from copy import deepcopy
from datetime import datetime, timezone
from threading import RLock
from typing import Any
from uuid import uuid4

from app.conversation import CONVERSATION_TTL_SECONDS, TURN_TIMEOUT_SECONDS, describe_exchange, messages_from_turns
from app.repository import ConversationBusy, ResourceNotFound
from app.retrieval.chunk_search import search_owned_chunks, source_line_range
from app.corpora import corpus_owner


class InMemoryStore:
    def _now(self):
        return datetime.now(timezone.utc)

    def __init__(self) -> None:
        self._documents: list[dict[str, Any]] = []
        self._document_contents: dict[str, bytes] = {}
        self._chunks: list[dict[str, Any]] = []
        self._system_prompts: dict[str, str] = {}
        self._conversations: dict[str, dict[str, Any]] = {}
        self._turns: dict[str, list[dict[str, Any]]] = {}
        self._lock = RLock()
        self._shares: dict[str, set[str]] = {}  # conversation_id -> set of user_ids with access


    def save_documents(self, user_id: str, documents: list[tuple[dict[str, Any], bytes, list[dict[str, Any]]]]) -> list[str]:
        prepared = deepcopy(documents)
        with self._lock:
            for document, content, chunks in prepared:
                self._documents.append({**document, 'user_id': user_id})
                self._document_contents[document['id']] = content
                self._chunks.extend({**chunk, 'document_id': document['id']} for chunk in chunks)
        return [document['embedding_status'] for document, _, _ in prepared]

    def list_documents(self, user_id: str, domain: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy([d for d in self._documents if d.get('user_id') == user_id
                             and (domain is None or (d.get('metadata') or {}).get('domain') == domain)])

    def get_document_content(self, user_id: str, document_id: str) -> bytes:
        with self._lock:
            if not any(d['id'] == document_id for d in self.list_documents(user_id)):
                raise ResourceNotFound()
            return self._document_contents[document_id]

    def list_chunks(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            document_ids = {d['id'] for d in self.list_documents(user_id)}
            return deepcopy([c for c in self._chunks if c['document_id'] in document_ids])

    def search_chat_chunks(self, user_id, query, domain, limit=3):
        """Search shared and personal chunks together."""
        if not user_id or not query.strip() or limit <= 0:
            return []

        corpus_chunks = self.list_chunks(corpus_owner(domain))

        documents = self.list_documents(user_id, domain)
        document_ids = {document['id'] for document in documents}
        personal_chunks = [
            chunk for chunk in self.list_chunks(user_id)
            if chunk['document_id'] in document_ids
        ]

        source_documents = {
            document['id']: document
            for document in self.list_documents(corpus_owner(domain)) + documents
        }
        chunks = corpus_chunks + personal_chunks
        first_chunks = {}
        for chunk in chunks:
            key = (chunk['document_id'], chunk.get('page_number'))
            first_chunks[key] = min(chunk['chunk_index'], first_chunks.get(key, chunk['chunk_index']))
        matches = search_owned_chunks(user_id, chunks, query, limit)
        for match in matches:
            document = source_documents[match['document_id']]
            metadata = document.get('metadata') or {}
            source = metadata.get('medical') or metadata.get('education') or {}
            key = (match['document_id'], match.get('page_number'))
            match.update(filename=document['filename'], authors=source.get('authors', []),
                         starts_page=match['chunk_index'] == first_chunks[key],
                         **source_line_range(match, metadata))
        return matches

    def get_system_prompt(self, user_id: str) -> str:
        with self._lock:
            return self._system_prompts.get(user_id, '')

    def set_system_prompt(self, user_id: str, prompt: str) -> None:
        with self._lock:
            if prompt:
                self._system_prompts[user_id] = prompt
            else:
                self._system_prompts.pop(user_id, None)

    def create_conversation(self, user_id: str, title: str, domain: str = "education") -> dict[str, Any]:
        now = self._now()
        conversation = dict(id=str(uuid4()), user_id=user_id, title=title, domain=domain, description=None,
                            created_at=now, updated_at=now)
        with self._lock:
            self._conversations[conversation['id']] = conversation
            self._turns[conversation['id']] = []
        return deepcopy(conversation)

    def list_conversations(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy([c for c in self._conversations.values() if c['user_id'] == user_id
                             and (self._now() - c['updated_at']).total_seconds() < CONVERSATION_TTL_SECONDS])

    def delete_conversation(self, user_id: str, conversation_id: str) -> None:
        with self._lock:
            self._owned_conversation(user_id, conversation_id)
            del self._conversations[conversation_id]
            self._turns.pop(conversation_id, None)
            self._shares.pop(conversation_id, None)

    def _owned_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        conversation = self._conversations.get(conversation_id)
        if (conversation is None or conversation['user_id'] != user_id
                or (self._now() - conversation['updated_at']).total_seconds() >= CONVERSATION_TTL_SECONDS):
            raise ResourceNotFound()
        return conversation

    def list_messages(self, user_id: str, conversation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            self._owned_conversation(user_id, conversation_id)
            return messages_from_turns(deepcopy(self._turns[conversation_id]))

    def start_turn(self, user_id: str, conversation_id: str, message: str) -> dict[str, Any]:
        with self._lock:
            conversation = self._owned_conversation(user_id, conversation_id)
            now = self._now()
            turns = self._turns[conversation_id]
            for turn in turns:
                if turn['status'] == 'pending':
                    if (now - turn['created_at']).total_seconds() < TURN_TIMEOUT_SECONDS:
                        raise ConversationBusy()
                    turn.update(status='failed', completed_at=now)
            history = deepcopy([t for t in turns if t['status'] == 'completed'][-10:])
            turn = dict(id=str(uuid4()), prompt=message, reply=None, status='pending',
                        created_at=now, completed_at=None)
            turns.append(turn)
            conversation['updated_at'] = now
            return {**deepcopy(turn), 'history': history, 'domain': conversation['domain']}

    def finish_turn(self, user_id: str, conversation_id: str, turn_id: str, reply: str | None,
                    sources: list[dict[str, Any]] | None = None, *, retrieval_match_percent: int | None = None,
                    answer_support: dict[str, Any] | None = None) -> None:
        with self._lock:
            conversation = self._owned_conversation(user_id, conversation_id)
            turn = next((t for t in self._turns[conversation_id] if t['id'] == turn_id), None)
            if turn is None:
                raise ResourceNotFound()
            if turn['status'] != 'pending':
                raise ConversationBusy()
            now = self._now()
            turn.update(status='completed' if reply is not None else 'failed', reply=reply, completed_at=now,
                        retrieval_match_percent=retrieval_match_percent if reply is not None else None,
                        sources=deepcopy(sources or []) if reply is not None else [],
                        answer_support=deepcopy(answer_support) if reply is not None else None)
            if reply is not None and conversation['description'] is None:
                conversation['description'] = describe_exchange(turn['prompt'], reply)
            conversation['updated_at'] = now

    def purge_expired_conversations(self, batch_size: int = 500) -> int:
        if batch_size <= 0:
            raise ValueError('batch_size must be positive')
        with self._lock:
            now = self._now()
            expired = [identifier for identifier, conversation in self._conversations.items()
                       if (now - conversation['updated_at']).total_seconds() >= CONVERSATION_TTL_SECONDS
                       and not any(turn['status'] == 'pending'
                                   and (now - turn['created_at']).total_seconds() < TURN_TIMEOUT_SECONDS
                                   for turn in self._turns[identifier])][:batch_size]
            for identifier in expired:
                del self._turns[identifier]
                del self._conversations[identifier]
                self._shares.pop(identifier, None)
            return len(expired)

    def set_conversation_shares(self, user_id: str, conversation_id: str, recipient_ids: list[str]) -> list[str]:
        with self._lock:
            self._owned_conversation(user_id, conversation_id)
            self._shares[conversation_id] = set(recipient_ids)
            return sorted(self._shares[conversation_id])

    def list_conversation_shares(self, user_id: str, conversation_id: str) -> list[str]:
        with self._lock:
            self._owned_conversation(user_id, conversation_id)
            return sorted(self._shares.get(conversation_id, set()))

    def _shared_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        # Same 404 for never shared, revoked, or expired, like _owned_conversation.
        conversation = self._conversations.get(conversation_id)
        if (conversation is None or user_id not in self._shares.get(conversation_id, set())
                or (self._now() - conversation['updated_at']).total_seconds() >= CONVERSATION_TTL_SECONDS):
            raise ResourceNotFound()
        return conversation

    def list_shared_conversations(self, user_id: str) -> list[dict[str, Any]]:
        with self._lock:
            shared = []
            for conversation_id in self._shares:
                try:
                    shared.append(self._shared_conversation(user_id, conversation_id))
                except ResourceNotFound:
                    continue
            return deepcopy(sorted(shared, key=lambda c: c['updated_at'], reverse=True))

    def get_shared_conversation(self, user_id: str, conversation_id: str) -> dict[str, Any]:
        with self._lock:
            conversation = self._shared_conversation(user_id, conversation_id)
            return {'conversation': deepcopy(conversation),
                    'messages': messages_from_turns(deepcopy(self._turns[conversation_id]))}
    
    def _build_timeline(self, conversation_id: str, conversation: dict[str, Any],
                        limit: int, after_ordinal: int) -> dict[str, Any]:
        # Ordinals start at 1, matching chat_turn.ordinal in PostgreSQL.
        numbered = [(ordinal, turn) for ordinal, turn in enumerate(self._turns[conversation_id], start=1)
                    if ordinal > after_ordinal]
        page = numbered[:limit]
        has_more = len(numbered) > limit

        events = []
        if after_ordinal == 0:
            events.append({'type': 'session_created', 'occurred_at': conversation['created_at']})
        for ordinal, turn in page:
            events.append({
                'type': 'turn',
                'occurred_at': turn['created_at'],
                'turn_id': turn['id'],
                'ordinal': ordinal,
                'status': turn['status'],
                'prompt_preview': turn['prompt'][:200],
                'reply_preview': turn['reply'][:300] if turn['reply'] is not None else None,
                'completed_at': turn['completed_at'],
            })
        return deepcopy({**conversation, 'events': events, 'has_more': has_more,
                         'next_after_ordinal': page[-1][0] if has_more else None})

    def get_conversation_timeline(self, user_id: str, conversation_id: str,
                                  limit: int = 50, after_ordinal: int = 0) -> dict[str, Any]:
        with self._lock:
            conversation = self._owned_conversation(user_id, conversation_id)
            return self._build_timeline(conversation_id, conversation, limit, after_ordinal)

    def get_shared_timeline(self, user_id: str, conversation_id: str,
                            limit: int = 50, after_ordinal: int = 0) -> dict[str, Any]:
        with self._lock:
            conversation = self._shared_conversation(user_id, conversation_id)
            return self._build_timeline(conversation_id, conversation, limit, after_ordinal)
