"""
SQLAlchemy models and schema migrations.

Rules (see .claude/database.md):
  - New table:  Add Model class here -> created via Base.metadata.create_all()
  - New column: Add to Model AND add a numbered migration to MIGRATIONS
  - Migrations are idempotent (IF NOT EXISTS / IF EXISTS) and NEVER commit;
    the runner owns the transaction.
"""
import os
import logging
import time
import datetime as dt
from typing import Optional
from sqlalchemy import (
    create_engine, Column, Integer, String, Float, DateTime,
    Text, Boolean, Date, ForeignKey, UniqueConstraint, func, text as sqltext,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, mapped_column, Mapped, Session

log = logging.getLogger(__name__)

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./test.db")
engine = create_engine(DATABASE_URL, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# MODELS (names: .claude/glossary.md)
# ---------------------------------------------------------------------------
class Recording(Base):
    """One Plaud recording (Aufnahme) with its imported content (Import)."""
    __tablename__ = "recordings"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    plaud_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(512), default="")
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    summary: Mapped[str] = mapped_column(Text, default="")
    segment_count: Mapped[int] = mapped_column(Integer, default=0)
    content_hash: Mapped[str] = mapped_column(String(64))
    is_plaud_processed: Mapped[bool] = mapped_column(Boolean, default=True)
    last_changed_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    verified_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    verified_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    trashed_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    discarded_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    analyzed_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # The lexicon run has read it (REQ-016); set by mark_recording_knowledge_done.
    knowledge_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # REQ-017: "" is a conversation, "ask" waits for the owner's decision until `decide_by` (None: no limit),
    # "documentation" belongs to `document_id` and is worked in once `documented_at` is set.
    purpose: Mapped[str] = mapped_column(String(16), default="", server_default="", index=True)
    decide_by: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_by: Mapped[str] = mapped_column(String(10), default="", server_default="")  # owner, title or timeout
    decided_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    document_id: Mapped[Optional[int]] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"),
                                                       nullable=True, index=True)
    documented_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Segment(Base):
    """One utterance of a recording's transcript."""
    __tablename__ = "segments"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    recording_id: Mapped[int] = mapped_column(
        ForeignKey("recordings.id", ondelete="CASCADE"), index=True
    )
    idx: Mapped[int] = mapped_column(Integer)
    speaker: Mapped[str] = mapped_column(String(255), default="")
    start_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    end_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    text: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Topic(Base):
    """A subject that runs through several conversations (Thema)."""
    __tablename__ = "topics"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sqltext("false"))
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Todo(Base):
    """A task taken from the conversations (Aufgabe)."""
    __tablename__ = "todos"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(300))
    detail: Mapped[str] = mapped_column(Text, default="")
    priority: Mapped[int] = mapped_column(Integer, default=3)
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    due_date: Mapped[Optional[dt.date]] = mapped_column(Date, nullable=True)
    topic_id: Mapped[Optional[int]] = mapped_column(ForeignKey("topics.id", ondelete="SET NULL"), nullable=True, index=True)
    recording_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recordings.id", ondelete="SET NULL"), nullable=True)
    created_by: Mapped[str] = mapped_column(String(10), default="owner")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    done_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Whom the owner has to talk to about it (D-030): names, one per line.
    people: Mapped[str] = mapped_column(Text, default="", server_default="")
    # "mine": the owner has to do it; "waiting": someone (in people) promised it to the owner (D-038).
    kind: Mapped[str] = mapped_column(String(10), default="mine", server_default="mine", index=True)


class TodoLink(Base):
    """Two tasks the owner linked (D-047); stored once, the lower id first."""
    __tablename__ = "todo_links"
    __table_args__ = (UniqueConstraint("low_id", "high_id", name="uq_todo_links_pair"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    low_id: Mapped[int] = mapped_column(ForeignKey("todos.id", ondelete="CASCADE"), index=True)
    high_id: Mapped[int] = mapped_column(ForeignKey("todos.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MindmapNode(Base):
    """Where the owner put a box on the Mindmap and how big he made it (D-054). Key "t<task id>" or "p<topic id>"."""
    __tablename__ = "mindmap_nodes"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    node_key: Mapped[str] = mapped_column(String(20), unique=True)
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    width: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    height: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonMapNode(Base):
    """Where the owner put a box on a person's Mindmap and how big he made it (D-058). Same keys as
    MindmapNode plus "person" for the person in the middle; one arrangement per person."""
    __tablename__ = "person_map_nodes"
    __table_args__ = (UniqueConstraint("person", "node_key"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    person: Mapped[str] = mapped_column(String(80))  # lower case
    node_key: Mapped[str] = mapped_column(String(20))
    x: Mapped[float] = mapped_column(Float)
    y: Mapped[float] = mapped_column(Float)
    width: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    height: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GlossaryTerm(Base):
    """The right spelling of a name or term (D-062), with an optional hint for telling it apart."""
    __tablename__ = "glossary_terms"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    canonical: Mapped[str] = mapped_column(String(120), unique=True)
    hint: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class GlossaryAlias(Base):
    """A known misspelling of a term; the same misspelling may belong to several terms (then it is ambiguous)."""
    __tablename__ = "glossary_aliases"
    __table_args__ = (UniqueConstraint("term_id", "alias"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    term_id: Mapped[int] = mapped_column(ForeignKey("glossary_terms.id", ondelete="CASCADE"))
    alias: Mapped[str] = mapped_column(String(120))


class GlossarySuggestion(Base):
    """A spelling correction waiting for the owner (status "open") or turned down ("rejected")."""
    __tablename__ = "glossary_suggestions"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    wrong: Mapped[str] = mapped_column(String(120))
    right: Mapped[str] = mapped_column(String(120))
    source: Mapped[str] = mapped_column(String(40), default="")
    hint: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(10), default="open")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonTopicHidden(Base):
    """The owner took this topic off this person (D-059); only the pair is stored, nothing else changes."""
    __tablename__ = "person_topic_hidden"
    __table_args__ = (UniqueConstraint("person", "topic_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    person: Mapped[str] = mapped_column(String(80))  # lower case
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id", ondelete="CASCADE"))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonProfile(Base):
    """The living profile of a person (D-057): role and unit, what they work on, what to raise next time."""
    __tablename__ = "person_profiles"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    role: Mapped[str] = mapped_column(String(200), default="", server_default="")
    current_work: Mapped[str] = mapped_column(Text, default="", server_default="")
    next_points: Mapped[str] = mapped_column(Text, default="", server_default="")
    # What the owner and this person agreed on (REQ-009, D-076): at most 15 short points, one per line.
    agreements: Mapped[str] = mapped_column(Text, default="", server_default="")
    updated_by: Mapped[str] = mapped_column(String(10), default="claude", server_default="claude")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PersonTopicNote(Base):
    """Where a topic stands with one person (D-057): one running note per person and topic."""
    __tablename__ = "person_topic_notes"
    __table_args__ = (UniqueConstraint("person", "topic_id", name="uq_person_topic_notes"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    person: Mapped[str] = mapped_column(String(80), index=True)  # lower case, the profile key
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id", ondelete="CASCADE"), index=True)
    note: Mapped[str] = mapped_column(Text)
    recording_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recordings.id", ondelete="SET NULL"), nullable=True)
    updated_by: Mapped[str] = mapped_column(String(10), default="claude", server_default="claude")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ExcludedPerson(Base):
    """A name the owner excluded (D-044): never suggested, never set by Claude."""
    __tablename__ = "excluded_people"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TodoEvent(Base):
    """One change to a task: who, when, from which recording, and the old and new values."""
    __tablename__ = "todo_events"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    todo_id: Mapped[int] = mapped_column(ForeignKey("todos.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(12))
    actor: Mapped[str] = mapped_column(String(10))
    recording_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recordings.id", ondelete="SET NULL"), nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    before_json: Mapped[str] = mapped_column(Text, default="{}")
    after_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TopicNote(Base):
    """What one recording said about a topic (one note per topic and recording)."""
    __tablename__ = "topic_notes"
    __table_args__ = (UniqueConstraint("topic_id", "recording_id", name="uq_topic_notes_topic_recording"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    topic_id: Mapped[int] = mapped_column(ForeignKey("topics.id", ondelete="CASCADE"), index=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"), index=True)
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Digest(Base):
    """The daily overview written by the routine (one per day, rewritten if it runs again)."""
    __tablename__ = "digests"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    day: Mapped[dt.date] = mapped_column(Date, unique=True)
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TextVersion(Base):
    """An earlier text of a daily overview or a topic note, kept when a later write replaced it."""
    __tablename__ = "text_versions"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(12), index=True)
    ref: Mapped[str] = mapped_column(String(64), index=True)
    body: Mapped[str] = mapped_column(Text)
    saved_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))


class OAuthCode(Base):
    """A one-time OAuth authorization code of the MCP server (stored as a hash, 60 s lifetime)."""
    __tablename__ = "oauth_codes"
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    redirect_uri: Mapped[str] = mapped_column(Text)
    code_challenge: Mapped[str] = mapped_column(String(128))
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OAuthToken(Base):
    """An OAuth access or refresh token of the MCP server. Only the SHA-256 hash is stored."""
    __tablename__ = "oauth_tokens"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    family_id: Mapped[str] = mapped_column(String(64), index=True)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SyncRequest(Base):
    """The owner asked for an import cycle now (D-041); the app's scheduler picks it up."""
    __tablename__ = "sync_requests"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    requested_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    new_recordings: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class AnalysisRun(Base):
    """One run of the server-side analysis (REQ-007) or of another routine (REQ-016, REQ-017). Ids only, no
    recording content."""
    __tablename__ = "analysis_runs"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(16), default="analysis", server_default="analysis")
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="running")
    recording_ids: Mapped[str] = mapped_column(String(200), default="")
    done_ids: Mapped[str] = mapped_column(String(200), default="")
    requests: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LlmTrace(Base):
    """One Claude API request (.claude/llm.md §3, REQ-007). Hashes and counts only, never content."""
    __tablename__ = "llm_traces"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    ts_utc: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), index=True)
    call_type: Mapped[str] = mapped_column(String(32))
    run_id: Mapped[Optional[int]] = mapped_column(ForeignKey("analysis_runs.id"), nullable=True, index=True)
    model: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16))
    stop_reason: Mapped[str] = mapped_column(String(32), default="")
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    request_hash: Mapped[str] = mapped_column(String(64), default="")
    response_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeEntry(Base):
    """One entry of the lexicon (REQ-016, D-090): a concept explained in general terms, without names."""
    __tablename__ = "knowledge_entries"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(120), unique=True)
    definition: Mapped[str] = mapped_column(String(300), default="", server_default="")
    from_conversations: Mapped[str] = mapped_column(Text, default="", server_default="")  # "Aus den Gesprächen"
    from_claude: Mapped[str] = mapped_column(Text, default="", server_default="")  # "Ergänzt von Claude"
    # The recording the lexicon run created it from: at most 3 new entries per recording (criterion 9).
    created_from_id: Mapped[Optional[int]] = mapped_column(ForeignKey("recordings.id", ondelete="SET NULL"),
                                                           nullable=True, index=True)
    updated_by: Mapped[str] = mapped_column(String(10), default="claude", server_default="claude")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeAlias(Base):
    """Another name of a lexicon entry: an abbreviation, the English or German form, another spelling."""
    __tablename__ = "knowledge_aliases"
    __table_args__ = (UniqueConstraint("entry_id", "alias"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("knowledge_entries.id", ondelete="CASCADE"), index=True)
    alias: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeSource(Base):
    """A recording that contributed to a lexicon entry."""
    __tablename__ = "knowledge_sources"
    __table_args__ = (UniqueConstraint("entry_id", "recording_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("knowledge_entries.id", ondelete="CASCADE"), index=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeExcluded(Base):
    """A title the owner does not want in the lexicon again (criterion 15)."""
    __tablename__ = "knowledge_excluded"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(120), unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KnowledgeCatchupEvent(Base):
    """The owner started ("start") or stopped ("stop") the lexicon catch-up (criterion 17); the last row counts."""
    __tablename__ = "knowledge_catchup_events"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    action: Mapped[str] = mapped_column(String(8))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Document(Base):
    """One documentation (REQ-017, D-091), for example a handover, built from recordings the owner marked."""
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(120), unique=True)
    overview: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentChapter(Base):
    """A subject area of a document (no parent) or one of its sub-chapters."""
    __tablename__ = "document_chapters"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    parent_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_chapters.id", ondelete="CASCADE"),
                                                     nullable=True, index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text, default="", server_default="")
    updated_by: Mapped[str] = mapped_column(String(10), default="claude", server_default="claude")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentChapterSource(Base):
    """A recording that contributed to a chapter."""
    __tablename__ = "document_chapter_sources"
    __table_args__ = (UniqueConstraint("chapter_id", "recording_id"),)
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    chapter_id: Mapped[int] = mapped_column(ForeignKey("document_chapters.id", ondelete="CASCADE"), index=True)
    recording_id: Mapped[int] = mapped_column(ForeignKey("recordings.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DocumentQuestion(Base):
    """Something a document still lacks. Status "deleted" stays, so that it is not asked again (criterion 13)."""
    __tablename__ = "document_questions"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), index=True)
    chapter_id: Mapped[Optional[int]] = mapped_column(ForeignKey("document_chapters.id", ondelete="SET NULL"),
                                                      nullable=True, index=True)
    text: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(10), default="open", server_default="open")
    created_by: Mapped[str] = mapped_column(String(10), default="claude", server_default="claude")
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ShortName(Base):
    """A person's short name (REQ-015, D-088). The full name and the surname are kept only as HMAC fingerprints
    (key REDACT_KEY), never in clear text; the first person keeps the shortest form."""
    __tablename__ = "short_names"
    id: Mapped[int] = mapped_column(primary_key=True)
    name_fp: Mapped[str] = mapped_column(String(64), unique=True)
    surname_fp: Mapped[str] = mapped_column(String(64), index=True)
    short_name: Mapped[str] = mapped_column(String(255), unique=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PlaudSession(Base):
    """The one current Plaud token pair (single row, id=1). Secret: never log or export."""
    __tablename__ = "plaud_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    access_token: Mapped[str] = mapped_column(Text, default="")
    refresh_token: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    seed_fingerprint: Mapped[str] = mapped_column(String(16), default="")
    refreshed_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    # Plaud turned the refresh token down (D-068); cleared by the next good renewal or a pasted token.
    rejected_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# ---------------------------------------------------------------------------
# SCHEMA MIGRATIONS
# ---------------------------------------------------------------------------
# Each migration is a function taking a Connection. It runs exactly once per
# database, tracked in the schema_migrations table. Rules:
#   - Numbered, ascending, never renumbered or removed once deployed.
#   - Idempotent DDL (IF NOT EXISTS / IF EXISTS) so a re-run cannot fail.
#   - No conn.commit() inside a migration: the runner holds one transaction
#     so a crash mid-way leaves the database untouched.
#
# Example:
#
#     def _migrate_001_example_priority(conn):
#         conn.execute(sqltext(
#             "ALTER TABLE IF EXISTS example_items "
#             "ADD COLUMN IF NOT EXISTS priority INTEGER DEFAULT 0;"
#         ))
#
#     MIGRATIONS = [
#         ("001_example_priority", _migrate_001_example_priority),
#     ]

def _migrate_001_recordings_discarded_at(conn):
    # Fresh databases get the column from create_all(); only Postgres needs the ALTER.
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext(
            "ALTER TABLE IF EXISTS recordings "
            "ADD COLUMN IF NOT EXISTS discarded_at TIMESTAMP WITH TIME ZONE;"
        ))


def _migrate_002_recordings_analyzed_at(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext(
            "ALTER TABLE IF EXISTS recordings "
            "ADD COLUMN IF NOT EXISTS analyzed_at TIMESTAMP WITH TIME ZONE;"
        ))


def _migrate_003_topics_excluded(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext(
            "ALTER TABLE IF EXISTS topics "
            "ADD COLUMN IF NOT EXISTS excluded BOOLEAN NOT NULL DEFAULT FALSE;"
        ))


def _migrate_004_todos_status_length(conn):
    # "in_progress" (D-028) needs more than the 10 characters the column had.
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS todos ALTER COLUMN status TYPE VARCHAR(20);"))


def _migrate_005_todos_people(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS todos ADD COLUMN IF NOT EXISTS people TEXT NOT NULL DEFAULT '';"))


def _migrate_006_todos_kind(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS todos ADD COLUMN IF NOT EXISTS kind VARCHAR(10) NOT NULL DEFAULT 'mine';"))
        conn.execute(sqltext("CREATE INDEX IF NOT EXISTS ix_todos_kind ON todos (kind);"))


def _migrate_007_sync_requests_finished(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS sync_requests ADD COLUMN IF NOT EXISTS finished_at TIMESTAMP WITH TIME ZONE;"))
        conn.execute(sqltext("ALTER TABLE IF EXISTS sync_requests ADD COLUMN IF NOT EXISTS new_recordings INTEGER NOT NULL DEFAULT 0;"))


def _migrate_008_plaud_sessions_rejected(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS plaud_sessions ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMP WITH TIME ZONE;"))


def _migrate_009_person_profiles_agreements(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS person_profiles ADD COLUMN IF NOT EXISTS agreements TEXT NOT NULL DEFAULT '';"))


def _migrate_010_recordings_knowledge_at(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext("ALTER TABLE IF EXISTS recordings ADD COLUMN IF NOT EXISTS knowledge_at TIMESTAMP WITH TIME ZONE;"))


def _migrate_011_analysis_runs_kind(conn):
    if conn.dialect.name == "postgresql":
        conn.execute(sqltext(
            "ALTER TABLE IF EXISTS analysis_runs ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'analysis';"))


def _migrate_012_recordings_documentation(conn):
    # create_all() has made the documents table by now, so the foreign key finds it.
    if conn.dialect.name == "postgresql":
        for column in ("purpose VARCHAR(16) NOT NULL DEFAULT ''", "decide_by TIMESTAMP WITH TIME ZONE",
                       "decided_by VARCHAR(10) NOT NULL DEFAULT ''", "decided_at TIMESTAMP WITH TIME ZONE",
                       "document_id INTEGER REFERENCES documents (id) ON DELETE SET NULL",
                       "documented_at TIMESTAMP WITH TIME ZONE"):
            conn.execute(sqltext(f"ALTER TABLE IF EXISTS recordings ADD COLUMN IF NOT EXISTS {column};"))
        conn.execute(sqltext("CREATE INDEX IF NOT EXISTS ix_recordings_purpose ON recordings (purpose);"))
        conn.execute(sqltext("CREATE INDEX IF NOT EXISTS ix_recordings_document_id ON recordings (document_id);"))


MIGRATIONS: list = [
    ("001_recordings_discarded_at", _migrate_001_recordings_discarded_at),
    ("002_recordings_analyzed_at", _migrate_002_recordings_analyzed_at),
    ("003_topics_excluded", _migrate_003_topics_excluded),
    ("004_todos_status_length", _migrate_004_todos_status_length),
    ("005_todos_people", _migrate_005_todos_people),
    ("006_todos_kind", _migrate_006_todos_kind),
    ("007_sync_requests_finished", _migrate_007_sync_requests_finished),
    ("008_plaud_sessions_rejected", _migrate_008_plaud_sessions_rejected),
    ("009_person_profiles_agreements", _migrate_009_person_profiles_agreements),
    ("010_recordings_knowledge_at", _migrate_010_recordings_knowledge_at),
    ("011_analysis_runs_kind", _migrate_011_analysis_runs_kind),
    ("012_recordings_documentation", _migrate_012_recordings_documentation),
]

# Advisory lock key: serialises schema setup when several replicas start at
# once (concurrent create_all() on a fresh Postgres collides on pg_type).
_SCHEMA_LOCK_KEY = 0x56564C54  # "VVLT"


DB_WAIT_SECONDS = 60
DB_RETRY_SECONDS = 5


def wait_for_database(db_engine, timeout: float = DB_WAIT_SECONDS, sleep=time.sleep, clock=time.monotonic) -> None:
    """Wait until the database answers (D-070). After Docker restarts all containers, a service can be up
    before Postgres is: one warning per try instead of a crash, and the error only after `timeout`."""
    deadline = clock() + timeout
    while True:
        try:
            with db_engine.connect() as conn:
                conn.execute(sqltext("SELECT 1"))
            return
        except OperationalError as exc:
            if clock() >= deadline:
                raise
            reason = str(exc.orig or exc).strip().splitlines()[0][:120]
            log.warning("Database not reachable yet, retrying in %d s reason=%s", DB_RETRY_SECONDS, reason)
            sleep(DB_RETRY_SECONDS)


def migrate_schema(db_engine=None):
    """
    Create tables and apply pending migrations. Called once at startup.
    Safe to run concurrently from several containers (Postgres advisory lock)
    and safe to re-run (tracked versions are skipped).
    """
    db_engine = db_engine or engine
    wait_for_database(db_engine)
    with db_engine.begin() as conn:
        if db_engine.dialect.name == "postgresql":
            conn.execute(sqltext("SELECT pg_advisory_xact_lock(:k)"), {"k": _SCHEMA_LOCK_KEY})
            # A migration must not freeze the other services behind an open transaction: give up
            # after a few seconds and let the container restart retry.
            conn.execute(sqltext("SET LOCAL lock_timeout = '10s'"))

        Base.metadata.create_all(conn)
        conn.execute(sqltext(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version VARCHAR(64) PRIMARY KEY, "
            "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        ))
        applied = {
            row[0] for row in
            conn.execute(sqltext("SELECT version FROM schema_migrations")).fetchall()
        }
        for version, func_ in MIGRATIONS:
            if version in applied:
                continue
            func_(conn)
            conn.execute(
                sqltext("INSERT INTO schema_migrations (version) VALUES (:v) "
                        "ON CONFLICT (version) DO NOTHING"),
                {"v": version},
            )
            log.info("Applied migration %s", version)
