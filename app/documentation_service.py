"""The documents (REQ-017 criteria 6 and 9 to 18, D-091): overview, chapters on two levels, open questions.

All rules live here; the tools of the documentation run and the web pages only call these functions. Claude
works on the one recording of its run and that recording's document; it cannot delete. Every replaced text is
kept in text_versions.
"""
import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

import todo_service as todos
from database import (AnalysisRun, Document, DocumentChapter, DocumentChapterSource, DocumentQuestion, Recording,
                      TextVersion, Todo)
from documentation_intake import DOCUMENTATION, find_document
from utils import LOCAL_TZ, as_utc

log = logging.getLogger(__name__)

RUN_KIND = "documentation"  # analysis_runs.kind
VERSION_KIND = "document"  # text_versions.kind
TITLE_MAX, OVERVIEW_MAX, BODY_MAX, QUESTION_MAX = 120, 1500, 8000, 500
OPEN, CLOSED, DELETED = "open", "closed", "deleted"  # document_questions.status


class DocumentError(ValueError):
    """A rejected request. The message is safe to show to the caller."""


class TitleTaken(DocumentError):
    def __init__(self, title: str):
        self.title = title
        super().__init__(f"'{title}' exists already in this place: change that one instead")


def _title(value: str) -> str:
    value = " ".join(value.split())
    if not value or len(value) > TITLE_MAX:
        raise DocumentError(f"title must have 1 to {TITLE_MAX} characters")
    return value


def _text(value: str, name: str, limit: int) -> str:
    value = value.replace("\r\n", "\n").strip()
    if len(value) > limit:
        raise DocumentError(f"{name} must have at most {limit} characters")
    return value


def _document(session: Session, document_id: int) -> Document:
    doc = session.get(Document, document_id)
    if doc is None:
        raise DocumentError(f"no document with id {document_id}")
    return doc


def _chapter(session: Session, document_id: int, chapter_id: int) -> DocumentChapter:
    chapter = session.get(DocumentChapter, chapter_id)
    if chapter is None or chapter.document_id != document_id:
        raise DocumentError(f"no chapter with id {chapter_id} in this document")
    return chapter


def _question(session: Session, document_id: int, question_id: int) -> DocumentQuestion:
    question = session.get(DocumentQuestion, question_id)
    if question is None or question.document_id != document_id or question.status == DELETED:
        raise DocumentError(f"no question with id {question_id} in this document")
    return question


def _remember(session: Session, ref: str, body: str, now: dt.datetime) -> None:
    if body:
        session.add(TextVersion(kind=VERSION_KIND, ref=ref, body=body, saved_at=now))


# --- the recording of the run (criterion 9) ---------------------------------------------------------
def run_recording(session: Session) -> Recording:
    """The one recording the documentation run is working on. Everything Claude writes goes to its document,
    whatever ids it sends."""
    run = session.scalar(select(AnalysisRun).where(AnalysisRun.kind == RUN_KIND)
                         .order_by(AnalysisRun.id.desc()).limit(1))
    rec = session.get(Recording, int(run.recording_ids)) if run is not None and run.status == "running" else None
    if (rec is None or rec.discarded_at is not None or rec.purpose != DOCUMENTATION or rec.document_id is None
            or rec.documented_at is not None):
        raise DocumentError("this recording is not waiting to be worked into a document (any more): stop here")
    return rec


def mark_documented(session: Session, now: dt.datetime) -> int:
    rec = run_recording(session)
    rec.documented_at = now
    session.commit()
    log.info("Recording worked into the document id=%s document=%s", rec.id, rec.document_id)
    return rec.id


# --- writes, by Claude (with `source_id`, the recording) and the owner ------------------------------
def _siblings(session: Session, document_id: int, parent_id: Optional[int]) -> list:
    where = DocumentChapter.parent_id.is_(None) if parent_id is None else DocumentChapter.parent_id == parent_id
    return list(session.scalars(select(DocumentChapter).where(DocumentChapter.document_id == document_id, where)
                                .order_by(DocumentChapter.position, DocumentChapter.id)))


def _check_place(session: Session, document_id: int, parent_id: Optional[int], title: str,
                 own: Optional[DocumentChapter] = None) -> None:
    """Two levels at most, and no two chapters of the same title in one place (criterion 11)."""
    if parent_id is not None:
        parent = _chapter(session, document_id, parent_id)
        if parent.parent_id is not None:
            raise DocumentError("only two levels: the parent must be a subject area, not a sub-chapter")
        if own is not None and (parent.id == own.id or _siblings(session, document_id, own.id)):
            raise DocumentError("only two levels: a subject area with sub-chapters cannot go into another one")
    for other in _siblings(session, document_id, parent_id):
        if (own is None or other.id != own.id) and other.title.lower() == title.lower():
            raise TitleTaken(other.title)


def _place(session: Session, chapter: DocumentChapter, position: Optional[int]) -> None:
    """Put the chapter at the 1-based `position` among its siblings, at the end without one."""
    rest = [c for c in _siblings(session, chapter.document_id, chapter.parent_id) if c.id != chapter.id]
    index = len(rest) if position is None else max(0, min(position - 1, len(rest)))
    for number, other in enumerate(rest[:index] + [chapter] + rest[index:], 1):
        other.position = number


def _touch(session: Session, document_id: int, now: dt.datetime) -> None:
    session.get(Document, document_id).updated_at = now


def _add_source(session: Session, chapter: DocumentChapter, recording_id: Optional[int], now: dt.datetime) -> None:
    if recording_id is not None and session.scalar(select(DocumentChapterSource.id).where(
            DocumentChapterSource.chapter_id == chapter.id,
            DocumentChapterSource.recording_id == recording_id)) is None:
        session.add(DocumentChapterSource(chapter_id=chapter.id, recording_id=recording_id, created_at=now))


def set_overview(session: Session, now: dt.datetime, document_id: int, text: str) -> None:
    doc, text = _document(session, document_id), _text(text, "overview", OVERVIEW_MAX)
    if text != doc.overview:
        _remember(session, f"{doc.id}:overview", doc.overview, now)
        doc.overview, doc.updated_at = text, now
    session.commit()


def add_chapter(session: Session, now: dt.datetime, document_id: int, *, title: str, text: str = "",
                parent_id: Optional[int] = None, position: Optional[int] = None,
                source_id: Optional[int] = None) -> DocumentChapter:
    _document(session, document_id)
    title, text = _title(title), _text(text, "text", BODY_MAX)
    _check_place(session, document_id, parent_id, title)
    chapter = DocumentChapter(document_id=document_id, parent_id=parent_id, title=title, body=text, position=0,
                              updated_by="owner" if source_id is None else "claude", created_at=now, updated_at=now)
    session.add(chapter)
    session.flush()
    _place(session, chapter, position)
    _add_source(session, chapter, source_id, now)
    _touch(session, document_id, now)
    session.commit()
    log.info("Chapter added id=%s document=%s recording=%s", chapter.id, document_id, source_id)
    return chapter


def update_chapter(session: Session, now: dt.datetime, document_id: int, chapter_id: int, *,
                   title: Optional[str] = None, text: Optional[str] = None,
                   source_id: Optional[int] = None) -> DocumentChapter:
    """Each value given replaces the old one as a whole; the old text is kept (criterion 10)."""
    chapter = _chapter(session, document_id, chapter_id)
    if title is not None:
        title = _title(title)
        _check_place(session, document_id, chapter.parent_id, title, own=chapter)
        if title != chapter.title:
            _remember(session, f"{chapter.id}:title", chapter.title, now)
            chapter.title = title
    if text is not None:
        text = _text(text, "text", BODY_MAX)
        if text != chapter.body:
            _remember(session, f"{chapter.id}:body", chapter.body, now)
            chapter.body = text
        _add_source(session, chapter, source_id, now)
    chapter.updated_by, chapter.updated_at = "owner" if source_id is None else "claude", now
    _touch(session, document_id, now)
    session.commit()
    log.info("Chapter changed id=%s document=%s by=%s", chapter.id, document_id, chapter.updated_by)
    return chapter


def move_chapter(session: Session, now: dt.datetime, document_id: int, chapter_id: int, *,
                 parent_id: Optional[int], position: Optional[int] = None) -> None:
    chapter = _chapter(session, document_id, chapter_id)
    _check_place(session, document_id, parent_id, chapter.title, own=chapter)
    chapter.parent_id = parent_id
    session.flush()
    _place(session, chapter, position)
    _touch(session, document_id, now)
    session.commit()


def step_chapter(session: Session, now: dt.datetime, document_id: int, chapter_id: int, step: int) -> None:
    """One place up (-1) or down (1) among its siblings."""
    chapter = _chapter(session, document_id, chapter_id)
    ids = [c.id for c in _siblings(session, document_id, chapter.parent_id)]
    move_chapter(session, now, document_id, chapter_id, parent_id=chapter.parent_id,
                 position=max(1, ids.index(chapter.id) + 1 + step))


def _key(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(" ?.")


def add_question(session: Session, now: dt.datetime, document_id: int, text: str, *,
                 chapter_id: Optional[int] = None, by: str) -> DocumentQuestion:
    _document(session, document_id)
    text = _text(" ".join(text.split()), "question", QUESTION_MAX)
    if not text:
        raise DocumentError("question must not be empty")
    if chapter_id is not None:
        _chapter(session, document_id, chapter_id)
    for other in session.scalars(select(DocumentQuestion).where(DocumentQuestion.document_id == document_id)):
        if _key(other.text) != _key(text):
            continue
        if other.status == OPEN:
            raise DocumentError(f"question {other.id} asks this already")
        if by == "claude" and other.status == DELETED:
            raise DocumentError("deleted by the owner: do not ask it again")
    question = DocumentQuestion(document_id=document_id, chapter_id=chapter_id, text=text, status=OPEN, created_by=by,
                                created_at=now, updated_at=now)
    session.add(question)
    _touch(session, document_id, now)
    session.commit()
    return question


def set_question_status(session: Session, now: dt.datetime, document_id: int, question_id: int, status: str) -> None:
    if status not in (OPEN, CLOSED, DELETED):
        raise DocumentError("unknown status")
    question = _question(session, document_id, question_id)
    question.status, question.updated_at = status, now
    _touch(session, document_id, now)
    session.commit()


# --- the owner only (criterion 16) ------------------------------------------------------------------
def rename(session: Session, now: dt.datetime, document_id: int, title: str) -> None:
    doc, title = _document(session, document_id), _title(title)
    other = find_document(session, title)
    if other is not None and other.id != doc.id:
        raise TitleTaken(other.title)
    if title != doc.title:
        _remember(session, f"{doc.id}:title", doc.title, now)
        doc.title, doc.updated_at = title, now
    session.commit()


def _drop_chapters(session: Session, ids: list) -> None:
    """Sources go, questions stay without a chapter, sub-chapters go before their subject areas."""
    for source in session.scalars(select(DocumentChapterSource).where(DocumentChapterSource.chapter_id.in_(ids))):
        session.delete(source)
    session.execute(update(DocumentQuestion).where(DocumentQuestion.chapter_id.in_(ids)).values(chapter_id=None))
    session.flush()
    chapters = session.scalars(select(DocumentChapter).where(DocumentChapter.id.in_(ids))).all()
    for chapter in sorted(chapters, key=lambda c: c.parent_id is None):
        session.delete(chapter)
        session.flush()


def delete_chapter(session: Session, now: dt.datetime, document_id: int, chapter_id: int) -> None:
    """The chapter and, for a subject area, its sub-chapters."""
    chapter = _chapter(session, document_id, chapter_id)
    _drop_chapters(session, [chapter.id] + [c.id for c in _siblings(session, document_id, chapter.id)])
    _touch(session, document_id, now)
    session.commit()
    log.info("Chapter deleted id=%s document=%s", chapter_id, document_id)


def delete_document(session: Session, document_id: int) -> None:
    """Its recordings stay marked as documentation, without a document, until the owner assigns them anew."""
    doc = _document(session, document_id)
    _drop_chapters(session, list(session.scalars(select(DocumentChapter.id)
                                                 .where(DocumentChapter.document_id == doc.id))))
    for question in session.scalars(select(DocumentQuestion).where(DocumentQuestion.document_id == doc.id)):
        session.delete(question)
    session.execute(update(Recording).where(Recording.document_id == doc.id).values(document_id=None))
    session.flush()
    session.delete(doc)
    session.commit()
    log.info("Document deleted id=%s", document_id)


# --- tasks of a recording that became documentation later (criterion 6) -----------------------------
def tasks_from(session: Session, recording_id: int) -> list:
    """The unfinished tasks the analysis created from this recording."""
    return session.scalars(select(Todo).where(Todo.recording_id == recording_id, Todo.created_by == "claude",
                                              Todo.status.in_(("open", "in_progress")))
                           .order_by(Todo.priority, Todo.id)).all()


def drop_tasks(session: Session, now: dt.datetime, recording_id: int, todo_ids: list, note: str) -> int:
    ids = [t.id for t in tasks_from(session, recording_id) if t.id in set(todo_ids)]
    for todo_id in ids:
        todos.update_todo(session, now, todo_id, actor="owner", status="dropped", note=note)
    return len(ids)


# --- reading ----------------------------------------------------------------------------------------
@dataclass
class ChapterRow:
    chapter: DocumentChapter
    number: str  # "2" or "2.1"
    sources: list  # recordings, oldest first
    children: list = field(default_factory=list)


@dataclass
class DocumentView:
    document: Document
    areas: list  # ChapterRow, each with its sub-chapters
    questions: list  # open and closed ones
    recordings: list  # oldest first

    @property
    def pending(self) -> int:
        """Recordings that still wait to be worked in."""
        return sum(1 for r in self.recordings if r.documented_at is None and r.discarded_at is None)

    def chapters(self) -> list:
        """Every chapter in reading order."""
        return [row for area in self.areas for row in [area, *area.children]]

    def open_questions(self) -> list:
        return [q for q in self.questions if q.status == OPEN]


def get_view(session: Session, document_id: int) -> Optional[DocumentView]:
    doc = session.get(Document, document_id)
    if doc is None:
        return None
    sources = {}
    for chapter_id, rec in session.execute(
            select(DocumentChapterSource.chapter_id, Recording)
            .join(Recording, Recording.id == DocumentChapterSource.recording_id)
            .join(DocumentChapter, DocumentChapter.id == DocumentChapterSource.chapter_id)
            .where(DocumentChapter.document_id == doc.id).order_by(Recording.started_at, Recording.id)):
        sources.setdefault(chapter_id, []).append(rec)
    areas = []
    for number, area in enumerate(_siblings(session, doc.id, None), 1):
        children = [ChapterRow(sub, f"{number}.{n}", sources.get(sub.id, []))
                    for n, sub in enumerate(_siblings(session, doc.id, area.id), 1)]
        areas.append(ChapterRow(area, str(number), sources.get(area.id, []), children))
    questions = session.scalars(select(DocumentQuestion).where(
        DocumentQuestion.document_id == doc.id, DocumentQuestion.status != DELETED)
        .order_by(DocumentQuestion.id)).all()
    recordings = session.scalars(select(Recording).where(Recording.document_id == doc.id)
                                 .order_by(Recording.started_at, Recording.id)).all()
    return DocumentView(doc, areas, questions, recordings)


@dataclass
class DocumentRow:
    document: Document
    chapters: int
    open_questions: int


def list_documents(session: Session) -> list:
    """Every document, the one changed last first."""
    chapters = dict(session.execute(select(DocumentChapter.document_id, func.count())
                                    .group_by(DocumentChapter.document_id)).all())
    questions = dict(session.execute(select(DocumentQuestion.document_id, func.count())
                                     .where(DocumentQuestion.status == OPEN)
                                     .group_by(DocumentQuestion.document_id)).all())
    return [DocumentRow(d, chapters.get(d.id, 0), questions.get(d.id, 0)) for d in
            session.scalars(select(Document).order_by(Document.updated_at.desc(), Document.id.desc()))]


def _day(moment: dt.datetime) -> str:
    return as_utc(moment).astimezone(LOCAL_TZ).strftime("%Y-%m-%d")


def model_text(session: Session, document_id: int) -> str:
    """What get_document shows the model: everything, with ids, sources and what the owner edited last."""
    view = get_view(session, document_id)
    lines = [f"# {view.document.title}", "", "## overview", view.document.overview or "-", "", "## chapters"]
    for row in view.chapters():
        origin = ", ".join(f"{r.id} ({_day(r.started_at)})" for r in row.sources) or "-"
        edited = ", edited last by the owner" if row.chapter.updated_by == "owner" else ""
        parent = f", parent_id {row.chapter.parent_id}" if row.chapter.parent_id else ""
        lines += ["", f"### {row.number} {row.chapter.title}",
                  f"(chapter_id {row.chapter.id}{parent}, from recordings: {origin}{edited})", row.chapter.body or "-"]
    if not view.areas:
        lines.append("There are no chapters yet.")
    lines += ["", "## questions"]
    asked = session.scalars(select(DocumentQuestion).where(DocumentQuestion.document_id == document_id)
                            .order_by(DocumentQuestion.id)).all()
    for q in asked:
        state = "deleted by the owner, do not ask it again" if q.status == DELETED else q.status
        place = f", chapter_id {q.chapter_id}" if q.chapter_id else ""
        lines.append(f"- question_id {q.id} ({state}{place}): {q.text}")
    if not asked:
        lines.append("There are no questions yet.")
    return "\n".join(lines)


def markdown(view: DocumentView, questions_heading: str = "", closing: str = "") -> str:
    """The document to hand over (criterion 17). Open questions only with a heading for them."""
    parts = [f"# {view.document.title}", view.document.overview]
    for area in view.areas:
        parts += [f"## {area.number} {area.chapter.title}", area.chapter.body]
        for sub in area.children:
            parts += [f"### {sub.number} {sub.chapter.title}", sub.chapter.body]
    if questions_heading and view.open_questions():
        parts += [f"## {questions_heading}", "\n".join(f"- {q.text}" for q in view.open_questions())]
    if closing:
        parts += ["---", closing]
    return "\n\n".join(p for p in parts if p) + "\n"


def map_data(view: DocumentView) -> dict:
    """The mind map: the document, its subject areas and their sub-chapters (criterion 15)."""
    def node(row):
        return {"id": f"c{row.chapter.id}", "label": row.chapter.title, "anchor": f"chapter-{row.chapter.id}",
                "children": [node(child) for child in row.children]}
    return {"id": "doc", "label": view.document.title, "children": [node(area) for area in view.areas]}
