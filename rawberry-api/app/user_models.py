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
    authors: list[str] = Field(default_factory=list)
    page_number: int | None = None
    passage: str

class SourceCitation(BaseModel):
    """A retrieved passage supplied as context, not proof of answer correctness."""

    document_id: str
    filename: str = Field(description="Filename exactly as uploaded, from stored document metadata.")
    page_number: int | None = Field(
        default=None, ge=1,
        description="1-based page position in the uploaded PDF, not a printed page label. Null for TXT/DOCX.",
    )
    chunk_index: int = Field(ge=0)
    excerpt: str
    citation_id: int | None = Field(default=None, ge=1)
    authors: list[str] = Field(default_factory=list)
    starts_page: bool | None = Field(default=None, exclude=True)
    source_start_line: int | None = Field(
        default=None, ge=1,
        description="First extracted text line covered by the passage (1-based, inclusive). PDF numbering restarts on each page; TXT/DOCX numbering spans the extracted document. Null when no source map is available.",
    )
    source_end_line: int | None = Field(
        default=None, ge=1,
        description="Last extracted text line covered by the passage (1-based, inclusive). These are extraction line numbers, not printed PDF line labels or proof of which claims the model used.",
    )


class RetrievalMetadata(BaseModel):
    retrieval_match_percent: int | None = Field(
        default=None, ge=0, le=100,
        description="Highest current-query passage similarity as a whole percentage; not answer confidence. Null when no passages were retrieved or for older messages.",
    )
    sources: list[ChatSource] = Field(default_factory=list, description="Sources cited by the visible answer.")
    retrieved_sources: list[SourceCitation] = Field(
        default_factory=list, description="All retrieved passages supplied for this question, in retrieval order.",
    )


class VerifiedCitation(SourceCitation):
    quote: str = Field(description="Complete sentence checked against the retrieved passage after whitespace normalization.")


ClaimSupportStatus = Literal["supported", "insufficient", "contradicted"]


class ClaimSupport(BaseModel):
    line: int = Field(ge=1)
    text: str
    support_status: ClaimSupportStatus | None = Field(
        default=None, description="Estimated support based on the model assessment and checked source sentence.",
    )
    verified: bool
    citation: VerifiedCitation | None = None
    source_quote: VerifiedCitation | None = Field(
        default=None, description="A checked source quote accompanying the claim separately from the exact-match citation.",
    )
    reason: Literal[
        "no_quote_proposed", "no_matching_complete_sentence", "answer_differs_from_source_quote",
    ] | None = None


class AnswerSupport(BaseModel):
    percent: int = Field(ge=0, le=100)
    verified_claims: int = Field(ge=0)
    claim_support_percent: int | None = Field(default=None, ge=0, le=100)
    supported_claims: int | None = Field(default=None, ge=0)
    total_claims: int = Field(ge=1)
    claims: list[ClaimSupport]


class ChatResponse(RetrievalMetadata):
    conversation_id: str
    turn_id: str
    reply: str
    answer_support: AnswerSupport | None = None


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


class MessageRecord(RetrievalMetadata):
    answer_support: AnswerSupport | None = Field(
        default=None, description="Claim support estimates and exact quote coverage. Null when unavailable.",
    )
    id: str
    turn_id: str
    role: Literal["user", "assistant"]
    content: str
    status: Literal["pending", "completed", "failed"]
    created_at: datetime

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