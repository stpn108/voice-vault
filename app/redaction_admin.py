"""Redacting the data stored before REQ-012 and REQ-015 were switched on, once, by the owner (D-089).

Owner-only: only the web UI imports this module. The same run counts (preview, rolled back) and changes
(applied): people get their short names in the order they first appeared, then every table that holds text or
names is rewritten in place. Task history is rewritten too, not added to, so the old names do not survive in it.
"""
import json
import logging
from collections import Counter

from sqlalchemy import delete, func, select, text as sqltext, update
from sqlalchemy.orm import Session

import redaction
from database import (Digest, Document, DocumentChapter, DocumentQuestion, ExcludedPerson, GlossaryAlias,
                      GlossarySuggestion, GlossaryTerm, KnowledgeAlias, KnowledgeEntry, KnowledgeExcluded, PersonMapNode, PersonProfile, PersonTopicHidden,
                      PersonTopicNote, Recording, Segment, ShortName, TextVersion, Todo, TodoEvent, Topic, TopicNote)

log = logging.getLogger(__name__)

TEXT, NAME, NAMES, KEY, JSON = "text", "name", "names", "key", "json"
# Shown in this order on the confirmation page; the keys are the string suffixes in strings.py.
TABLES = ("people", "recordings", "segments", "todos", "todo_events", "topics", "topic_notes", "person_profiles",
          "person_notes", "excluded_people", "digests", "text_versions", "glossary", "knowledge", "documents")
VACUUMED = ("short_names", "recordings", "segments", "todos", "todo_events", "topics", "topic_notes",
            "person_profiles", "person_topic_notes", "person_topic_hidden", "person_map_nodes", "excluded_people",
            "digests", "text_versions", "glossary_terms", "glossary_aliases", "glossary_suggestions",
            "knowledge_entries", "knowledge_aliases", "knowledge_excluded", "documents", "document_chapters",
            "document_questions")


def _key_name(key: str) -> str:
    """A lower-case person key ("anna becker") written like a name, so a person first seen here gets a short
    form in the usual case."""
    return " ".join(w[:1].upper() + w[1:] for w in key.split())


def _names_in_order(session: Session) -> list:
    """Every person name stored, oldest first: speakers by their first recording, task people by the task's
    creation, then profiles and excluded names."""
    seen = []
    for speaker, _, _ in session.execute(select(Segment.speaker, func.min(Recording.started_at), func.min(Segment.start_ms))
                                         .join(Recording, Recording.id == Segment.recording_id).group_by(Segment.speaker)
                                         .order_by(func.min(Recording.started_at), func.min(Segment.start_ms))):
        seen.append(speaker)
    for people in session.scalars(select(Todo.people).where(Todo.people != "").order_by(Todo.created_at, Todo.id)):
        seen += [n for n in people.split("\n") if n]
    seen += session.scalars(select(PersonProfile.name).order_by(PersonProfile.id)).all()
    seen += session.scalars(select(ExcludedPerson.name).order_by(ExcludedPerson.id)).all()
    return seen


class _Run:
    def __init__(self, session: Session, privacy: redaction.Settings):
        self.session = session
        self.redactor = redaction.Redactor(session, privacy)
        self.counts = Counter()

    def change(self, kind: str, value):
        r = self.redactor
        if not isinstance(value, str) or not value:
            return value
        if kind == TEXT:
            return r.text(value)
        if kind == NAME:
            return r.name(value)
        if kind == NAMES:
            return "\n".join(r.name(n) for n in value.split("\n"))
        if kind == KEY:
            shortened = r.name(_key_name(value))
            return value if shortened == _key_name(value) else shortened.lower()
        data = json.loads(value)
        if not isinstance(data, dict):
            return value
        changed = {k: ([r.name(n) if isinstance(n, str) else n for n in v] if k == "people" and isinstance(v, list)
                       else r.text(v) if isinstance(v, str) else v) for k, v in data.items()}
        return value if changed == data else json.dumps(changed, sort_keys=True, ensure_ascii=False)

    def rewrite(self, label: str, model, fields: dict, unique: tuple = ()) -> None:
        """Rewrite `fields` (column -> kind) of every row. `unique` names the columns of a unique constraint
        that the rewrite touches: a row that would collide with another is deleted, the other one wins."""
        columns = [getattr(model, c) for c in dict.fromkeys(list(fields) + list(unique))]
        rows = self.session.execute(select(model.id, *columns)).all()
        planned = []
        for row in rows:
            values = {c: self.change(kind, getattr(row, c)) for c, kind in fields.items()}
            values = {c: v for c, v in values.items() if v != getattr(row, c)}
            planned.append((row, values))
        occupied = {tuple(getattr(row, c) for c in unique) for row, values in planned if not values} if unique else set()
        updates, gone = [], []
        for row, values in planned:
            if not values:
                continue
            if unique:
                key = tuple(values.get(c, getattr(row, c)) for c in unique)
                if key in occupied:
                    gone.append(row.id)
                    continue
                occupied.add(key)
            updates.append({"id": row.id, **values})
        if updates:
            self.session.execute(update(model), updates)
        if gone:
            self.session.execute(delete(model).where(model.id.in_(gone)))
        self.counts[label] += len(updates) + len(gone)

    def unique_names(self, label: str, model, column: str) -> None:
        """Topic names and document titles are unique and other rows hang on them: a name that is taken gets
        " (2)", nothing is deleted."""
        rows = self.session.execute(select(model.id, getattr(model, column))).all()
        names = {name.lower() for _, name in rows}
        for row_id, name in rows:
            new = self.change(TEXT, name)
            if new == name:
                continue
            candidate, number = new, 2
            while candidate.lower() in names:
                candidate, number = f"{new} ({number})", number + 1
            names.add(candidate.lower())
            self.session.execute(update(model).where(model.id == row_id).values({column: candidate}))
            self.counts[label] += 1

    def glossary(self) -> None:
        """A term with the company name goes with its aliases; a term with a shortened name keeps the short form
        and loses its aliases (they spelled the full name); suggestions and aliases that name either go."""
        canonicals = {c for c in self.session.scalars(select(GlossaryTerm.canonical))}
        for term in self.session.scalars(select(GlossaryTerm)).all():
            new, hint = self.change(TEXT, term.canonical), self.change(TEXT, term.hint)
            if new != term.canonical:
                self.session.execute(delete(GlossaryAlias).where(GlossaryAlias.term_id == term.id))
                if redaction.PLACEHOLDER in new or new in canonicals:
                    self.session.delete(term)
                else:
                    canonicals.add(new)
                    term.canonical, term.hint = new, hint
                self.counts["glossary"] += 1
            elif hint != term.hint:
                term.hint = hint
                self.counts["glossary"] += 1
        for alias in self.session.scalars(select(GlossaryAlias)).all():
            if self.change(TEXT, alias.alias) != alias.alias:
                self.session.delete(alias)
                self.counts["glossary"] += 1
        for found in self.session.scalars(select(GlossarySuggestion)).all():
            if any(self.change(TEXT, v) != v for v in (found.wrong, found.right, found.hint)):
                self.session.delete(found)
                self.counts["glossary"] += 1
        self.session.flush()

    def knowledge(self) -> None:
        """Lexicon titles are unique like topic names: a title that is taken gets " (2)", no entry is deleted
        (D-090). Other names and excluded titles that collide go, the other one wins."""
        texts = ("title", "definition", "from_conversations", "from_claude")
        rows = self.session.execute(select(KnowledgeEntry.id, *(getattr(KnowledgeEntry, c) for c in texts))).all()
        titles = {row.title.lower() for row in rows}
        for row in rows:
            values = {c: self.change(TEXT, getattr(row, c)) for c in texts}
            values = {c: v for c, v in values.items() if v != getattr(row, c)}
            if not values:
                continue
            if "title" in values:
                candidate, number = values["title"], 2
                while candidate.lower() in titles:
                    candidate, number = f"{values['title']} ({number})", number + 1
                titles.add(candidate.lower())
                values["title"] = candidate
            self.session.execute(update(KnowledgeEntry).where(KnowledgeEntry.id == row.id).values(**values))
            self.counts["knowledge"] += 1
        self.rewrite("knowledge", KnowledgeAlias, {"alias": TEXT}, unique=("entry_id", "alias"))
        self.rewrite("knowledge", KnowledgeExcluded, {"title": TEXT}, unique=("title",))


def cleanup(session: Session, privacy: redaction.Settings, apply: bool) -> dict:
    """Rows changed per table (TABLES). With `apply` the changes are committed, else rolled back."""
    run = _Run(session, privacy)
    if not run.redactor.active:
        return {label: 0 for label in TABLES}
    names = _names_in_order(session)
    run.redactor.reserve(n for n in names if redaction.split_name(n) is None)
    before = session.scalar(select(func.count()).select_from(ShortName))
    for name in names:
        run.redactor.short_name(name)
    run.counts["people"] = session.scalar(select(func.count()).select_from(ShortName)) - before
    run.rewrite("recordings", Recording, {"title": TEXT, "summary": TEXT})
    run.rewrite("segments", Segment, {"speaker": NAME, "text": TEXT})
    run.rewrite("todos", Todo, {"title": TEXT, "detail": TEXT, "people": NAMES})
    run.rewrite("todo_events", TodoEvent, {"note": TEXT, "before_json": JSON, "after_json": JSON})
    run.unique_names("topics", Topic, "name")
    run.rewrite("topic_notes", TopicNote, {"note": TEXT})
    run.rewrite("person_profiles", PersonProfile, {"name": NAME, "role": TEXT, "current_work": TEXT,
                                                   "next_points": TEXT, "agreements": TEXT}, unique=("name",))
    run.rewrite("person_notes", PersonTopicNote, {"person": KEY, "note": TEXT}, unique=("person", "topic_id"))
    run.rewrite("person_notes", PersonTopicHidden, {"person": KEY}, unique=("person", "topic_id"))
    run.rewrite("person_notes", PersonMapNode, {"person": KEY}, unique=("person", "node_key"))
    run.rewrite("excluded_people", ExcludedPerson, {"name": NAME}, unique=("name",))
    run.rewrite("digests", Digest, {"body": TEXT})
    run.rewrite("text_versions", TextVersion, {"body": TEXT})
    run.glossary()
    run.knowledge()
    run.unique_names("documents", Document, "title")
    run.rewrite("documents", Document, {"overview": TEXT})
    run.rewrite("documents", DocumentChapter, {"title": TEXT, "body": TEXT})
    run.rewrite("documents", DocumentQuestion, {"text": TEXT})
    counts = {label: run.counts[label] for label in TABLES}
    if not apply:
        session.rollback()
        return counts
    session.commit()
    log.info("Stored data redacted %s", " ".join(f"{label}={count}" for label, count in counts.items()))
    if any(counts.values()) and session.get_bind().dialect.name == "postgresql":
        _vacuum(session)
    return counts


def _vacuum(session: Session) -> None:
    """VACUUM FULL rewrites the tables, so the old row versions with the names leave the data files. It cannot
    run in a transaction; the table names are this module's own constants."""
    with session.get_bind().connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        for table in VACUUMED:
            conn.execute(sqltext(f"VACUUM FULL {table}"))
    log.info("Vacuumed tables=%d", len(VACUUMED))
