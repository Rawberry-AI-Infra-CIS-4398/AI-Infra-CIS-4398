"""User-scoped contracts; identity is supplied by the trusted upstream service."""
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocumentRecord(BaseModel):
    id: str
    user_id: str
    filename: str
    file_type: str
    size_bytes: int
    chunk_count: int = 0
    embedding_status: str = "pending"
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentChunk(BaseModel):
    document_id: str
    chunk_index: int
    page_number: int | None = None
    text: str
    status: str = "pending"


class SystemPromptRequest(RequestModel):
    prompt: str = Field(default="", max_length=2000)


class SystemPromptResponse(BaseModel):
    user_id: str
    prompt: str


ChatDomain = Literal["medical", "education"]


class ConversationRequest(RequestModel):
    domain: ChatDomain
    title: str = Field(default="New conversation", min_length=1, max_length=200)


class ConversationRecord(BaseModel):
    domain: ChatDomain
    id: str
    user_id: str
    title: str
    description: str | None = Field(default=None, max_length=300)
    created_at: datetime
    updated_at: datetime


class ChatRequest(RequestModel):
    conversation_id: UUID
    message: str = Field(min_length=1, max_length=20000)

class ChatSource(BaseModel):
    citation_id: int
    document_id: str
    filename: str
    authors: list[str] = []
    page_number: int | None = None
    passage: str

class ChatResponse(BaseModel):
    conversation_id: str
    turn_id: str
    reply: str
    sources: list[ChatSource] = []

class ChatStatusEvent(BaseModel):
    request_id: str
    elapsed_ms: int = Field(default=0, ge=0)
    status: Literal["received", "generating", "completed", "failed"]
    message: str
    response: ChatResponse | None = None


class ChatDeltaEvent(BaseModel):
    request_id: str
    elapsed_ms: int = Field(default=0, ge=0)
    conversation_id: str
    turn_id: str
    delta: str


class MessageRecord(BaseModel):
    id: str
    turn_id: str
    role: Literal["user", "assistant"]
    content: str
    status: Literal["pending", "completed", "failed"]
    created_at: datetime
    sources: list[ChatSource] = []

UserId = Annotated[str, StringConstraints(pattern=r'^[!-~]{1,128}$')]

class ShareRequest(RequestModel):
    user_ids: list[UserId] = Field(max_length=50)

class ShareResponse(BaseModel):
    user_ids: list[str]

class SharedConversation(BaseModel):
    conversation: ConversationRecord
    messages: list[MessageRecord]

class TimelineEvent(BaseModel):
    type: Literal["session_created", "turn"]
    occurred_at: datetime
    turn_id: str | None = None
    ordinal: int | None = None
    status: Literal["pending", "completed", "failed"] | None = None
    prompt_preview: str | None = None
    reply_preview: str | None = None
    completed_at: datetime | None = None


class ConversationTimeline(BaseModel):
    id: str
    title: str
    domain: ChatDomain
    description: str | None = None
    created_at: datetime
    updated_at: datetime
    events: list[TimelineEvent]
    has_more: bool = False
    next_after_ordinal: int | None = None