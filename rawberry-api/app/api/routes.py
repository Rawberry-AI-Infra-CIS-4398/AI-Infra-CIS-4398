import anyio
import logging
from time import perf_counter
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import HTTPException

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool

from app.conversation import source_fields
from app.corpora import corpus_owner, require_developer
from app.models import HealthResponse, RootResponse, UploadErrorResponse, UploadResponse
from app.repository import Repository, StorageError
from app.services.chat_service import ChatService
from app.services.document_service import DocumentService
from app.user_context import require_user
from app.user_models import (ChatDeltaEvent, ChatDomain, ChatRequest, ChatResponse, ChatStatusEvent, ConversationRecord,
                             ConversationRequest, ConversationTimeline, DocumentRecord, MessageRecord, ShareRequest,
                             ShareResponse, SharedConversation, SystemPromptRequest, SystemPromptResponse)

logger = logging.getLogger(__name__)
router = APIRouter()
User = Annotated[str, Depends(require_user)]
TimelineLimit = Annotated[int, Query(ge=1, le=200, description='Maximum turns per page (1-200).')]
AfterOrdinal = Annotated[int, Query(ge=0, description='Return turns after this ordinal. '
                                                       'Pass next_after_ordinal from the previous page.')]


class _ChatStreamingResponse(StreamingResponse):
    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            # Ensure generator cleanup runs even if sending to a disconnected
            # client fails while the generator is suspended at a yield.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()


def get_store(request: Request) -> Repository:
    return request.app.state.store


def get_chat_service(store: Repository = Depends(get_store)) -> ChatService:
    return ChatService(store)


def get_document_service(store: Repository = Depends(get_store)) -> DocumentService:
    return DocumentService(store)


@router.get('/', response_model=RootResponse)
def read_root() -> RootResponse:
    """Return the API status message and endpoint list."""
    return RootResponse(message='RAWBerry API is running', available_endpoints=[
        '/health', '/health/db', '/upload', '/uploadmedical', '/uploadedu', '/chat',
        '/me/system-prompt', '/conversations', '/conversations/{conversation_id}', '/conversations/{conversation_id}/messages',
        '/conversations/{conversation_id}/shares', '/shared', '/shared/{conversation_id}',
    ])


@router.get('/health', response_model=HealthResponse)
def health() -> HealthResponse:
    """Check that the API process is running."""
    return HealthResponse(status='healthy')


@router.get('/health/db', responses={503: {'description': 'Database unavailable or not configured'}})
def database_health(store: Repository = Depends(get_store)) -> JSONResponse:
    """Check connectivity to the configured PostgreSQL database.

    Returns 503 if the database is unavailable or not configured, including memory mode.
    """
    from app.postgres_repository import PostgresRepository

    headers = {'Cache-Control': 'no-store'}
    if not isinstance(store, PostgresRepository):
        return JSONResponse(status_code=503, headers=headers,
                            content={'status': 'unhealthy', 'database': 'not_configured'})
    try:
        store.check_database_connection()
    except StorageError:
        return JSONResponse(status_code=503, headers=headers,
                            content={'status': 'unhealthy', 'database': 'unavailable'})
    return JSONResponse(headers=headers, content={'status': 'healthy', 'database': 'connected'})


def register_corpus_routes(path: str, domain: str) -> None:
    @router.get(path, response_model=list[DocumentRecord], description=(
        f'List metadata for {domain} source documents in the shared RAG corpus. '
        'Returns the shared collection, independently of user identity. '
        'No X-User-ID or X-Developer-Key header is required. File contents are not returned.'
    ))
    def get_documents(store: Repository = Depends(get_store)):
        return store.list_documents(corpus_owner(domain))

    source_type = 'education JSON files' if domain == 'education' else 'source JSON files'
    description = (
        f'Upload source documents, including {source_type}, to the shared {domain} RAG corpus. '
        'Requires X-Developer-Key matching the configured developer upload key; no X-User-ID is required. '
        'Use repeated multipart files fields for multiple files. Supports PDF, DOCX, and UTF-8 TXT.'
    )
    description += (
        ' Also accepts UTF-8 .json source objects with a nonempty text array and optional '
        'authors, institution, citation, title, header, date_published, date_added, '
        'start_page, and source_id.'
    )
    if domain == 'medical':
        description += (
            ' Medical JSON may instead contain body sections with heading, paragraphs, '
            'and nested subsections, an optional abstract, and author objects with names.'
        )
    description += ' Source metadata is preserved separately from searchable text.'


    @router.post(path, response_model=list[UploadResponse], status_code=201, description=description,
                 dependencies=[Depends(require_developer)], responses={
                     400: {'model': UploadErrorResponse}, 413: {'model': UploadErrorResponse},
                 })
    def upload_document(
        files: Annotated[list[UploadFile], File(..., json_schema_extra={'items': {'type': 'string', 'format': 'binary'}})],
        service: DocumentService = Depends(get_document_service),
    ):
        return service.upload_document(corpus_owner(domain), files)


register_corpus_routes('/uploadmedical', 'medical')
register_corpus_routes('/uploadedu', 'education')


# User uploads go through the same ingestion as the corpora, scoped to X-User-ID and the
# frontend's domain; chats only search the user's uploads from their own domain.
@router.get('/upload', response_model=list[DocumentRecord])
def get_user_documents(domain: ChatDomain, user_id: User, store: Repository = Depends(get_store)):
    """List the current user's document metadata.

    Requires X-User-ID and query parameter domain (medical or education).
    Returns personal uploads for that domain, excluding the shared corpus and file contents.
    """
    return store.list_documents(user_id, domain)


@router.post('/upload', response_model=list[UploadResponse], status_code=201, responses={
    400: {'model': UploadErrorResponse}, 413: {'model': UploadErrorResponse},
})
def upload_user_document(
    user_id: User,
    domain: Annotated[ChatDomain, Form()],
    files: Annotated[list[UploadFile], File(..., json_schema_extra={'items': {'type': 'string', 'format': 'binary'}})],
    service: DocumentService = Depends(get_document_service),
):
    """Upload personal PDF, DOCX, or TXT files.

    Requires X-User-ID and multipart domain (medical or education).
    Use repeated multipart files fields for multiple files. Each Swagger
    'Add string item' slot is a file picker, not a pasted-text input. Select a
    file in every added slot. All selected files are validated before any are stored.
    """
    return service.upload_document(user_id, files, domain)


@router.get('/me/system-prompt', response_model=SystemPromptResponse)
def get_system_prompt(user_id: User, store: Repository = Depends(get_store)):
    """Read the current user's response preferences. Requires X-User-ID."""
    return SystemPromptResponse(user_id=user_id, prompt=store.get_system_prompt(user_id))


@router.put('/me/system-prompt', response_model=SystemPromptResponse)
def set_system_prompt(request: SystemPromptRequest, user_id: User, store: Repository = Depends(get_store)):
    """Set or clear the current user's response preferences.

    Requires X-User-ID. Send an empty prompt to clear the saved preferences.
    """
    prompt = request.prompt.strip()
    store.set_system_prompt(user_id, prompt)
    return SystemPromptResponse(user_id=user_id, prompt=prompt)


@router.post('/conversations', response_model=ConversationRecord, status_code=201)
def create_conversation(request: ConversationRequest, user_id: User, store: Repository = Depends(get_store)):
    """Create a conversation with a fixed medical or education domain.

    Requires X-User-ID. Use the returned conversation ID when sending chat messages.
    """
    return store.create_conversation(user_id, request.title, request.domain)


@router.get('/conversations', response_model=list[ConversationRecord])
def list_conversations(user_id: User, store: Repository = Depends(get_store)):
    """List the current user's non-expired conversations.

    Requires X-User-ID. Conversations shared by other users are listed through GET /shared.
    """
    return store.list_conversations(user_id)


@router.delete('/conversations/{conversation_id}', status_code=204, response_class=Response,
               responses={404: {'description': 'Conversation missing, expired, or not owned by this user'}})
def delete_conversation(conversation_id: UUID, user_id: User, store: Repository = Depends(get_store)):
    """Permanently delete an owned conversation, its messages, and sharing access.

    Supply the owner's X-User-ID header. Uploaded documents and user preferences
    are preserved. Deletion is allowed during generation; late results cannot
    restore the conversation. Success returns 204 with no response body.
    """
    store.delete_conversation(user_id, str(conversation_id))
    return Response(status_code=204)


@router.get('/conversations/{conversation_id}/messages', response_model=list[MessageRecord])
def list_messages(conversation_id: UUID, user_id: User, store: Repository = Depends(get_store)):
    """Read the owner's saved conversation messages.

    Requires the owner's X-User-ID. Recipients read shared messages through GET /shared/{conversation_id}.
    """
    return store.list_messages(user_id, str(conversation_id))

@router.get('/conversations/{conversation_id}/timeline', response_model=ConversationTimeline,
            responses={404: {'description': 'Conversation missing, expired, or not owned by this user'}})
def get_timeline(conversation_id: UUID, user_id: User, limit: TimelineLimit = 50,
                 after_ordinal: AfterOrdinal = 0, store: Repository = Depends(get_store)):
    """Show a start-to-end timeline of an owned conversation (FR-08), one page at a time.

    Requires the owner's X-User-ID. The first page (after_ordinal=0) starts with
    session_created, followed by turns in order with short prompt/reply previews.
    When has_more is true, request the next page with after_ordinal=next_after_ordinal.
    """
    return store.get_conversation_timeline(user_id, str(conversation_id), limit, after_ordinal)


@router.get('/shared/{conversation_id}/timeline', response_model=ConversationTimeline,
            responses={404: {'description': 'Conversation missing, expired, or not shared with this user'}})
def get_shared_timeline(conversation_id: UUID, user_id: User, limit: TimelineLimit = 50,
                        after_ordinal: AfterOrdinal = 0, store: Repository = Depends(get_store)):
    """Show one page of a shared conversation's timeline (FR-08).

    Requires the recipient's X-User-ID and an active sharing grant. Access is read-only.
    Paginate the same way as GET /conversations/{conversation_id}/timeline.
    """
    return store.get_shared_timeline(user_id, str(conversation_id), limit, after_ordinal)


@router.put('/conversations/{conversation_id}/shares', response_model=ShareResponse)
def set_shares(conversation_id: UUID, request: ShareRequest, user_id: User, store: Repository = Depends(get_store)):
    """Replace the users granted read-only access to an owned conversation.

    Requires the owner's X-User-ID. Send the complete recipient list in user_ids;
    omitted recipients lose access. An empty list revokes all sharing. Owners cannot add themselves.
    """
    if user_id in request.user_ids:
        raise HTTPException(422, 'You cannot share a conversation with yourself.')
    return ShareResponse(user_ids=store.set_conversation_shares(user_id, str(conversation_id), request.user_ids))

@router.get('/conversations/{conversation_id}/shares', response_model=ShareResponse)
def get_shares(conversation_id: UUID, user_id: User, store: Repository = Depends(get_store)):
    """List users granted access to an owned conversation.

    Requires the owner's X-User-ID. Returns recipient user IDs, rather than conversation messages.
    """
    return ShareResponse(user_ids=store.list_conversation_shares(user_id, str(conversation_id)))

@router.get('/shared', response_model=list[ConversationRecord])
def list_shared(user_id: User, store: Repository = Depends(get_store)):
    """List conversations shared with the current user.

    Requires the recipient's X-User-ID. Use GET /shared/{conversation_id} to read a listed conversation's messages.
    """
    return store.list_shared_conversations(user_id)

@router.get('/shared/{conversation_id}', response_model=SharedConversation)
def get_shared(conversation_id: UUID, user_id: User, store: Repository = Depends(get_store)):
    """Read a conversation and its messages shared with the current user.

    Requires the recipient's X-User-ID and an active sharing grant. Access is read-only.
    """
    return store.get_shared_conversation(user_id, str(conversation_id))


@router.post('/chat', response_class=StreamingResponse,
             responses={200: {'content': {'text/event-stream': {}}}})
def chat(request: ChatRequest, user_id: User, service: ChatService = Depends(get_chat_service)):
    """Stream progress updates and Gemini answer chunks over SSE, then save the completed exchange.

    Append each delta event to the displayed answer. The completed status contains
    the full saved reply, claim assessments, and checked source quotes. A failed
    status marks an incomplete answer. Requires an owned conversation and
    X-User-ID. The response is always text/event-stream. Each event includes
    elapsed_ms from handler entry, excluding network transit and validation.
    """
    started_at = perf_counter()

    def elapsed_ms() -> int:
        return max(0, int((perf_counter() - started_at) * 1000))

    turn = service.prepare_turn(user_id, request)
    request_id = str(uuid4())

    async def events():
        # Run each blocking provider step in a worker and explicitly close the
        # iterator on disconnect, including when no model chunk was requested.
        stream = service.stream_reply(user_id, request, turn)
        started = False
        completed = False
        parts = []
        try:
            for status, message in [('received', 'Your message was received.'), ('generating', 'Generating a response.')]:
                yield _format_status_event(ChatStatusEvent(request_id=request_id, status=status, message=message,
                                                           elapsed_ms=elapsed_ms()))
            try:
                started = True
                async for delta in iterate_in_threadpool(stream):
                    parts.append(delta)
                    event = ChatDeltaEvent(request_id=request_id, conversation_id=str(request.conversation_id),
                                           turn_id=turn['id'], delta=delta, elapsed_ms=elapsed_ms())
                    yield f'event: delta\ndata: {event.model_dump_json()}\n\n'
            except Exception:
                logger.exception(
                    'Chat streaming generation failed: request_id=%s conversation_id=%s turn_id=%s',
                    request_id, request.conversation_id, turn['id'],
                )
                yield _format_status_event(ChatStatusEvent(request_id=request_id, status='failed',
                                                           message='The response could not be generated.', elapsed_ms=elapsed_ms()))
                return
            completed = True
            response = ChatResponse(conversation_id=str(request.conversation_id), turn_id=turn['id'],
                                    reply=''.join(parts),
                                    retrieval_match_percent=turn.get('retrieval_match_percent'),
                                    **source_fields(turn.get('sources', [])),
                                    answer_support=turn.get('answer_support'))
            yield _format_status_event(ChatStatusEvent(request_id=request_id, status='completed',
                                                       message='Response complete.', response=response, elapsed_ms=elapsed_ms()))
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(stream.close)
                if not started and not completed:
                    await run_in_threadpool(service.fail_turn, user_id, request, turn)

    return _ChatStreamingResponse(events(), media_type='text/event-stream',
                                  headers={'Cache-Control': 'no-cache', 'X-Accel-Buffering': 'no'})


def _format_status_event(event: ChatStatusEvent) -> str:
    return f'event: status\ndata: {event.model_dump_json()}\n\n'
