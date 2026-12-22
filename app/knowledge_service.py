"""The lexicon (REQ-016, D-090): concepts from the conversations, explained in general terms, without names.

All rules live here; the lexicon tools and the web pages only call these functions. Claude reads, adds and
updates entries; merging, deleting and excluding are the owner's, and no tool reaches them. Every replaced
text is kept in text_versions.
"""
import datetime as dt
import difflib
import logging
import re
from dataclasses import dataclass
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

import documentation_intake
import todo_service as todos
from database import (KnowledgeAlias, KnowledgeCatchupEvent, KnowledgeEntry, KnowledgeExcluded, KnowledgeSource,
                      PersonProfile, Recording, ShortName, TextVersion)
from redaction import PLACEHOLDER
from utils import as_utc

log = logging.getLogger(__name__)

TITLE_MAX = 120  # also the limit of an other name
ALIASES_MAX = 20  # other names per entry
TEXT_LIMITS = {"definition": 300, "from_conversations": 2000, "from_claude": 3000}
NEW_PER_RECORDING = 3
SIMILAR_RATIO = 0.85
ACTORS = ("claude", "owner")
VERSION_KIND = "knowledge"
CATCHUP_ACTIONS = ("start", "stop")
_SEPARATORS = re.compile(r"[-_./]")
UNSET = object()  # "not given", as opposed to "" which clears a text


class KnowledgeError(ValueError):
    """A rejected request. The message is safe to show to the caller."""


class NameTaken(KnowledgeError):
    def __init__(self, title: str):
        self.title = title
        super().__init__(f"exists as '{title}': use update_knowledge")


class SimilarName(KnowledgeError):
    def __init__(self, title: str, alias: str = ""):
        self.title, self.alias = title, alias
        shown = f"'{title}'" + (f" ({alias})" if alias else "")
        super().__init__(f"similar to {shown}: update that entry, or pass allow_similar if it is a different concept")


class Excluded(KnowledgeError):
    def __init__(self):
        super().__init__("excluded by the owner: record nothing about it")


class NamesPeople(KnowledgeError):
    def __init__(self):
        super().__init__("names a person or the company: the lexicon holds general knowledge only; "
                         "company matters belong in topics")


# --- names and the duplicate filter (criteria 6 and 7) --------------------------------------------
def normalize(name: str) -> str:
    """Lower case; hyphens, dots, underscores and slashes count as spaces; runs of spaces as one."""
    return " ".join(_SEPARATORS.sub(" ", name or "").lower().split())


def similar(a: str, b: str) -> bool:
    """Two different normalized names that probably mean the same concept."""
    if not a or not b or a == b:
        return False
    short, long_ = sorted((a.split(), b.split()), key=len)
    if set(short) <= set(long_):
        return True
    if len(short) == 1 and len(long_) > 1 and short[0] == "".join(word[0] for word in long_):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= SIMILAR_RATIO


def _clean_name(value, what: str = "title") -> str:
    if not isinstance(value, str):
        raise KnowledgeError(f"{what} must be text")
    value = " ".join(value.split())
    if len(value) < 2 or len(value) > TITLE_MAX:
        raise KnowledgeError(f"{what} must have 2 to {TITLE_MAX} characters")
    return value


def _clean_aliases(values, title: str) -> list:
    """Other names in the given order, without repeats and without the title itself."""
    if isinstance(values, str):
        values = [line for line in re.split(r"[\n,;]", values) if line.strip()]
    if not isinstance(values, (list, tuple)):
        raise KnowledgeError("other names must be a list")
    result, seen = [], {normalize(title)}
    for value in values:
        alias = _clean_name(value, "other name")
        if normalize(alias) not in seen:
            seen.add(normalize(alias))
            result.append(alias)
    if len(result) > ALIASES_MAX:
        raise KnowledgeError(f"at most {ALIASES_MAX} other names per entry")
    return result


def _text(value, field: str) -> str:
    if not isinstance(value, str):
        raise KnowledgeError(f"{field} must be text")
    value = value.strip()
    if len(value) > TEXT_LIMITS[field]:
        raise KnowledgeError(f"{field} must have at most {TEXT_LIMITS[field]} characters")
    return value


def all_names(session: Session) -> list:
    """(entry, name, is_title) for every title and other name."""
    entries = {e.id: e for e in session.scalars(select(KnowledgeEntry))}
    names = [(e, e.title, True) for e in entries.values()]
    names += [(entries[a.entry_id], a.alias, False) for a in session.scalars(select(KnowledgeAlias))
              if a.entry_id in entries]
    return names


def find(session: Session, name: str) -> Optional[KnowledgeEntry]:
    """The entry with this title or other name, compared normalized."""
    key = normalize(name)
    return next((entry for entry, other, _ in all_names(session) if normalize(other) == key), None) if key else None


def _excluded_keys(session: Session) -> list:
    return [normalize(row.title) for row in session.scalars(select(KnowledgeExcluded))]


def _check_names(session: Session, names: list, own_id: Optional[int], *, allow_similar: bool,
                 check_similar: bool, check_excluded: bool) -> None:
    """Refuse names another entry holds (always), similar ones (unless allowed) and excluded ones."""
    others = [(entry, other, is_title) for entry, other, is_title in all_names(session) if entry.id != own_id]
    excluded = _excluded_keys(session) if check_excluded else []
    for name in names:
        key = normalize(name)
        if any(key == ex or similar(key, ex) for ex in excluded):
            raise Excluded()
        for entry, other, _ in others:
            if normalize(other) == key:
                raise NameTaken(entry.title)
        if check_similar and not allow_similar:
            for entry, other, is_title in others:
                if similar(key, normalize(other)):
                    raise SimilarName(entry.title, "" if is_title else other)


# --- nothing about people or the company (criterion 11) -------------------------------------------
def _known_names(session: Session) -> list:
    names = set(session.scalars(select(ShortName.short_name)))
    names |= set(session.scalars(select(PersonProfile.name)))
    names |= set(todos.excluded_people(session))
    return sorted((n for n in names if n and len(n.strip()) >= 2), key=len, reverse=True)


def _guard(session: Session, values: list) -> None:
    texts = [v for v in values if isinstance(v, str) and v]
    if any(PLACEHOLDER.lower() in text.lower() for text in texts):
        raise NamesPeople()
    names = _known_names(session)
    if not names:
        return
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(" ".join(n.split())) for n in names) + r")(?!\w)",
                         re.IGNORECASE)
    if any(pattern.search(text) for text in texts):
        raise NamesPeople()


# --- writes ---------------------------------------------------------------------------------------
def _recording(session: Session, recording_id) -> int:
    if isinstance(recording_id, bool) or not isinstance(recording_id, int):
        raise KnowledgeError("recording_id is required")
    rec = session.get(Recording, recording_id)
    if rec is None or rec.discarded_at is not None:
        raise KnowledgeError(f"no recording with id {recording_id}")
    return recording_id


def _add_source(session: Session, entry: KnowledgeEntry, recording_id: int, now: dt.datetime) -> None:
    exists = session.scalar(select(KnowledgeSource).where(KnowledgeSource.entry_id == entry.id,
                                                          KnowledgeSource.recording_id == recording_id))
    if exists is None:
        session.add(KnowledgeSource(entry_id=entry.id, recording_id=recording_id, created_at=now))


def _remember(session: Session, entry: KnowledgeEntry, field: str, body: str, now: dt.datetime) -> None:
    """Keep a text a write replaces (as D-020): it can be read and restored."""
    if body:
        session.add(TextVersion(kind=VERSION_KIND, ref=f"{entry.id}:{field}", body=body, saved_at=now))


def _set_texts(session: Session, entry: KnowledgeEntry, texts: dict, now: dt.datetime) -> None:
    for field, value in texts.items():
        if getattr(entry, field) != value:
            _remember(session, entry, field, getattr(entry, field), now)
            setattr(entry, field, value)


def add_entry(session: Session, now: dt.datetime, *, title: str, recording_id: int, definition: str,
              aliases=(), from_conversations: str = "", from_claude: str = "",
              allow_similar: bool = False) -> KnowledgeEntry:
    """A new entry from the lexicon run (criteria 5 to 9, 11)."""
    title = _clean_name(title)
    aliases = _clean_aliases(aliases, title)
    texts = {"definition": _text(definition, "definition"),
             "from_conversations": _text(from_conversations, "from_conversations"),
             "from_claude": _text(from_claude, "from_claude")}
    if not texts["definition"]:
        raise KnowledgeError("definition must not be empty")
    recording_id = _recording(session, recording_id)
    _check_names(session, [title] + aliases, None, allow_similar=allow_similar, check_similar=True,
                 check_excluded=True)
    created = session.scalar(select(func.count()).select_from(KnowledgeEntry)
                             .where(KnowledgeEntry.created_from_id == recording_id))
    if created >= NEW_PER_RECORDING:
        raise KnowledgeError(f"limit of {NEW_PER_RECORDING} new entries for recording {recording_id} reached: "
                             "update existing entries instead")
    _guard(session, [title, *aliases, *texts.values()])
    entry = KnowledgeEntry(title=title, created_from_id=recording_id, updated_by="claude", created_at=now,
                           updated_at=now, **texts)
    session.add(entry)
    session.flush()
    for alias in aliases:
        session.add(KnowledgeAlias(entry_id=entry.id, alias=alias, created_at=now))
    _add_source(session, entry, recording_id, now)
    session.commit()
    log.info("Lexicon entry added id=%s recording=%s aliases=%d", entry.id, recording_id, len(aliases))
    return entry


def update_entry(session: Session, now: dt.datetime, *, name: str, recording_id: int, add_aliases=(),
                 definition=UNSET, from_conversations=UNSET, from_claude=UNSET) -> KnowledgeEntry:
    """The lexicon run rewrites the given texts of an entry as a whole and adds other names (criterion 10)."""
    entry = find(session, name or "")
    if entry is None:
        raise KnowledgeError(f"unknown entry '{name}': list_knowledge shows the titles and other names")
    recording_id = _recording(session, recording_id)
    own = {normalize(a.alias) for a in _aliases(session, entry.id)}
    new_aliases = [a for a in _clean_aliases(add_aliases, entry.title) if normalize(a) not in own]
    if len(own) + len(new_aliases) > ALIASES_MAX:
        raise KnowledgeError(f"at most {ALIASES_MAX} other names per entry")
    texts = {field: _text(value, field) for field, value in
             (("definition", definition), ("from_conversations", from_conversations), ("from_claude", from_claude))
             if value is not UNSET}
    if texts.get("definition") == "":
        raise KnowledgeError("definition must not be empty")
    _check_names(session, new_aliases, entry.id, allow_similar=True, check_similar=False, check_excluded=True)
    _guard(session, [*new_aliases, *texts.values()])
    _set_texts(session, entry, texts, now)
    for alias in new_aliases:
        session.add(KnowledgeAlias(entry_id=entry.id, alias=alias, created_at=now))
    _add_source(session, entry, recording_id, now)
    entry.updated_by, entry.updated_at = "claude", now
    session.commit()
    log.info("Lexicon entry updated id=%s recording=%s fields=%s aliases_added=%d",
             entry.id, recording_id, sorted(texts), len(new_aliases))
    return entry


# --- the owner (criteria 13 to 15) ----------------------------------------------------------------
OWNER_FIELDS = ("title", "aliases", "definition", "from_conversations", "from_claude")


def owner_update(session: Session, now: dt.datetime, entry_id: int, field: str, value: str) -> KnowledgeEntry:
    """One field as the owner typed it. Names follow criterion 6; there is no other check."""
    entry = session.get(KnowledgeEntry, entry_id)
    if entry is None:
        raise KnowledgeError(f"no entry with id {entry_id}")
    if field not in OWNER_FIELDS:
        raise KnowledgeError(f"unknown field '{field}'")
    if field == "title":
        title = _clean_name(value)
        _check_names(session, [title], entry.id, allow_similar=True, check_similar=False, check_excluded=False)
        for alias in _aliases(session, entry.id):  # an other name that is now the title is no other name
            if normalize(alias.alias) == normalize(title):
                session.delete(alias)
        if title != entry.title:
            _remember(session, entry, "title", entry.title, now)
            entry.title = title
    elif field == "aliases":
        aliases = _clean_aliases(value, entry.title)
        _check_names(session, aliases, entry.id, allow_similar=True, check_similar=False, check_excluded=False)
        for alias in _aliases(session, entry.id):
            session.delete(alias)
        session.flush()
        for alias in aliases:
            session.add(KnowledgeAlias(entry_id=entry.id, alias=alias, created_at=now))
    else:
        texts = {field: _text(value, field)}
        if texts.get("definition") == "":
            raise KnowledgeError("definition must not be empty")
        _set_texts(session, entry, texts, now)
    entry.updated_by, entry.updated_at = "owner", now
    session.commit()
    log.info("Lexicon entry changed by the owner id=%s field=%s", entry.id, field)
    return entry


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def merge(session: Session, now: dt.datetime, source_id: int, target_id: int) -> KnowledgeEntry:
    """Entry `source_id` goes into `target_id` (criterion 14); nothing of it is lost."""
    source, target = session.get(KnowledgeEntry, source_id), session.get(KnowledgeEntry, target_id)
    if source is None or target is None or source.id == target.id:
        raise KnowledgeError("pick two different entries")
    own = {normalize(target.title)} | {normalize(a.alias) for a in _aliases(session, target.id)}
    moved = [source.title] + [a.alias for a in _aliases(session, source.id)]
    for alias in moved:
        if normalize(alias) not in own:
            own.add(normalize(alias))
            session.add(KnowledgeAlias(entry_id=target.id, alias=alias, created_at=now))
    for src in session.scalars(select(KnowledgeSource).where(KnowledgeSource.entry_id == source.id)).all():
        _add_source(session, target, src.recording_id, now)
        session.delete(src)
    for field, limit in TEXT_LIMITS.items():
        addition = getattr(source, field)
        if not addition:
            continue
        old = getattr(target, field)
        combined = f"{old}\n\n{addition}" if old else addition
        _remember(session, target, field, old, now)
        if len(combined) > limit:
            _remember(session, target, field, combined, now)
        setattr(target, field, _cut(combined, limit))
    for alias in _aliases(session, source.id):
        session.delete(alias)
    target.updated_by, target.updated_at = "owner", now
    session.delete(source)
    session.commit()
    log.info("Lexicon entries merged source=%s target=%s", source_id, target_id)
    return target


def delete(session: Session, entry_id: int, *, exclude: bool = False) -> Optional[str]:
    """Delete an entry with its other names and sources; with `exclude` its title is not created again.
    Returns the title, or None for an unknown id."""
    entry = session.get(KnowledgeEntry, entry_id)
    if entry is None:
        return None
    title = entry.title
    for row in _aliases(session, entry.id) + session.scalars(
            select(KnowledgeSource).where(KnowledgeSource.entry_id == entry.id)).all():
        session.delete(row)
    session.delete(entry)
    if exclude and normalize(title) not in _excluded_keys(session):
        session.add(KnowledgeExcluded(title=title))
    session.commit()
    log.info("Lexicon entry deleted id=%s excluded=%s", entry_id, exclude)
    return title


def excluded_titles(session: Session) -> list:
    return session.scalars(select(KnowledgeExcluded).order_by(func.lower(KnowledgeExcluded.title))).all()


def release(session: Session, excluded_id: int) -> bool:
    row = session.get(KnowledgeExcluded, excluded_id)
    if row is None:
        return False
    session.delete(row)
    session.commit()
    log.info("Lexicon title released id=%s", excluded_id)
    return True


# --- reading --------------------------------------------------------------------------------------
@dataclass
class Source:
    recording_id: int
    started_at: dt.datetime
    title: str
    discarded: bool


@dataclass
class EntryRow:
    entry: KnowledgeEntry
    aliases: list
    sources: list


def _aliases(session: Session, entry_id: int) -> list:
    return session.scalars(select(KnowledgeAlias).where(KnowledgeAlias.entry_id == entry_id)
                           .order_by(KnowledgeAlias.id)).all()


def _sources(session: Session, entry_id: int) -> list:
    rows = session.execute(select(Recording).join(KnowledgeSource, KnowledgeSource.recording_id == Recording.id)
                           .where(KnowledgeSource.entry_id == entry_id)).scalars().all()
    sources = [Source(r.id, as_utc(r.started_at), r.title, r.discarded_at is not None) for r in rows]
    return sorted(sources, key=lambda s: s.started_at, reverse=True)


def get_entry(session: Session, entry_id: int) -> Optional[EntryRow]:
    entry = session.get(KnowledgeEntry, entry_id)
    if entry is None:
        return None
    return EntryRow(entry, [a.alias for a in _aliases(session, entry.id)], _sources(session, entry.id))


def list_entries(session: Session, query: str = "") -> list:
    """Every entry A to Z, or those whose title, other names or texts contain `query` (any case)."""
    needle = " ".join((query or "").split()).lower()
    aliases = {}
    for alias in session.scalars(select(KnowledgeAlias).order_by(KnowledgeAlias.id)):
        aliases.setdefault(alias.entry_id, []).append(alias.alias)
    counts = dict(session.execute(select(KnowledgeSource.entry_id, func.count())
                                  .group_by(KnowledgeSource.entry_id)).all())
    rows = []
    for entry in session.scalars(select(KnowledgeEntry)):
        names = aliases.get(entry.id, [])
        haystack = " ".join([entry.title, *names, entry.definition, entry.from_conversations, entry.from_claude])
        if needle and needle not in " ".join(haystack.split()).lower():
            continue
        rows.append((EntryRow(entry, names, []), counts.get(entry.id, 0)))
    return sorted(rows, key=lambda row: row[0].entry.title.lower())


def list_text(session: Session) -> str:
    """What list_knowledge shows the model (criterion 8)."""
    lines = []
    for row, _ in list_entries(session):
        names = f" (also: {', '.join(row.aliases)})" if row.aliases else ""
        lines.append(f"- {row.entry.title}{names}: {row.entry.definition}")
    hidden = len(_excluded_keys(session))
    if not lines:
        lines.append("The lexicon has no entries yet.")
    if hidden:
        lines.append(f"({hidden} further titles are excluded by the owner: record nothing about them)")
    return "\n".join(lines)


def entry_text(session: Session, name: str) -> Optional[str]:
    """What get_knowledge shows the model: the whole entry, or None for an unknown name."""
    entry = find(session, name or "")
    if entry is None:
        return None
    row = get_entry(session, entry.id)
    return "\n".join([
        f"# {entry.title}",
        f"Other names: {', '.join(row.aliases) or '-'}",
        f"Sources: {len(row.sources)} recording(s)",
        "", "## definition", entry.definition,
        "", "## from_conversations", entry.from_conversations or "-",
        "", "## from_claude", entry.from_claude or "-",
    ])


# --- the run's marker and the catch-up (criteria 2 and 17) ----------------------------------------
def mark_done(session: Session, now: dt.datetime, recording_id: int) -> bool:
    """Mark a recording as read by the lexicon run. Returns False if it already was."""
    rec = session.get(Recording, _recording(session, recording_id))
    if rec.knowledge_at is not None:
        return False
    rec.knowledge_at = now
    session.commit()
    log.info("Recording marked read for the lexicon id=%s", recording_id)
    return True


def catchup_running(session: Session) -> bool:
    last = session.scalar(select(KnowledgeCatchupEvent).order_by(KnowledgeCatchupEvent.id.desc()).limit(1))
    return last is not None and last.action == "start"


def set_catchup(session: Session, now: dt.datetime, action: str) -> bool:
    """Start or stop the catch-up. Returns False if it already was in that state."""
    if action not in CATCHUP_ACTIONS:
        raise KnowledgeError(f"action must be one of {', '.join(CATCHUP_ACTIONS)}")
    if catchup_running(session) == (action == "start"):
        return False
    session.add(KnowledgeCatchupEvent(action=action, created_at=now))
    session.commit()
    log.info("Lexicon catch-up %s", "started" if action == "start" else "stopped")
    return True


def _older_unread(lookback_start: dt.datetime):
    return (Recording.discarded_at.is_(None), Recording.knowledge_at.is_(None),
            Recording.started_at < lookback_start, documentation_intake.is_conversation())


def catchup_ids(session: Session, lookback_start: dt.datetime, limit: int) -> list:
    """The next older recordings for the catch-up, oldest first."""
    return session.scalars(select(Recording.id).where(*_older_unread(lookback_start))
                           .order_by(Recording.started_at, Recording.id).limit(limit)).all()


@dataclass
class CatchupStatus:
    running: bool
    remaining: int
    hours: float


def catchup_status(session: Session, lookback_start: dt.datetime) -> CatchupStatus:
    count, duration = session.execute(select(func.count(), func.coalesce(func.sum(Recording.duration_ms), 0))
                                      .where(*_older_unread(lookback_start))).one()
    return CatchupStatus(catchup_running(session), count, round(duration / 3_600_000, 1))
