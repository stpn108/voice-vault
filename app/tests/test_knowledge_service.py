"""The lexicon's rules (REQ-016, D-090): entries, the duplicate filter, the guard, the owner's changes."""
import datetime as dt

import pytest
from sqlalchemy import select

import knowledge_service as svc
from database import (KnowledgeAlias, KnowledgeEntry, KnowledgeSource, PersonProfile, ShortName, TextVersion)
from tests.helpers import add_recording

NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.timezone.utc)
RAG_DEF = "Ein Sprachmodell beantwortet Fragen mithilfe einer Suche in eigenen Dokumenten."


def _rag(session, rec_id, **overrides):
    values = dict(title="Retrieval Augmented Generation", aliases=["RAG"], recording_id=rec_id, definition=RAG_DEF,
                  from_conversations="Im Gespräch ging es um die Qualität der Suche.",
                  from_claude="RAG verbindet ein Sprachmodell mit einer Suche in eigenen Dokumenten.")
    values.update(overrides)
    return svc.add_entry(session, NOW, **values)


@pytest.fixture
def rec(db_session):
    return add_recording(db_session, 1)


# --- criterion 5: what an entry holds -------------------------------------------------------------
def test_req_016_entry_holds_title_other_names_texts_and_source(db_session, rec):
    entry = _rag(db_session, rec.id)
    row = svc.get_entry(db_session, entry.id)
    assert (row.entry.title, row.aliases, row.entry.definition) == ("Retrieval Augmented Generation", ["RAG"], RAG_DEF)
    assert row.entry.from_conversations and row.entry.from_claude and row.entry.updated_by == "claude"
    assert [s.recording_id for s in row.sources] == [rec.id]


@pytest.mark.parametrize("field, limit", [("definition", 300), ("from_conversations", 2000), ("from_claude", 3000)])
def test_req_016_texts_have_their_limits(db_session, rec, field, limit):
    with pytest.raises(svc.KnowledgeError, match=f"at most {limit}"):
        _rag(db_session, rec.id, **{field: "x" * (limit + 1)})


def test_req_016_title_longer_than_120_is_refused(db_session, rec):
    with pytest.raises(svc.KnowledgeError, match="120"):
        _rag(db_session, rec.id, title="x" * 121)


# --- criteria 6 and 7: the duplicate filter -------------------------------------------------------
@pytest.mark.parametrize("title, aliases", [
    ("rag", []),
    ("Retrieval-Augmented Generation", []),
    ("retrieval_augmented  generation", []),
    ("Vektorsuche mit Sprachmodell", ["RAG"]),
])
def test_req_016_the_same_name_is_refused_even_with_allow_similar(db_session, rec, title, aliases):
    _rag(db_session, rec.id)
    with pytest.raises(svc.NameTaken, match="exists as 'Retrieval Augmented Generation': use update_knowledge"):
        _rag(db_session, rec.id, title=title, aliases=aliases, allow_similar=True)


@pytest.mark.parametrize("title, shown", [
    ("RAG-Architektur", "'Retrieval Augmented Generation' (RAG)"),
    ("Retrieval Augmented Generations", "'Retrieval Augmented Generation'"),
])
def test_req_016_a_similar_name_needs_allow_similar(db_session, rec, title, shown):
    _rag(db_session, rec.id)
    with pytest.raises(svc.SimilarName) as caught:
        _rag(db_session, rec.id, title=title, aliases=[])
    assert str(caught.value) == (f"similar to {shown}: update that entry, or pass allow_similar if it is a different "
                                 "concept")
    assert _rag(db_session, rec.id, title=title, aliases=[], allow_similar=True).title == title


@pytest.mark.parametrize("a, b, expected", [
    ("OAuth", "OAuth 2.0", True),
    ("RAG", "RAG Architektur", True),
    ("LLM", "Large Language Model", True),
    ("Feature Store", "Feature Stores", True),
    ("Feature Store", "Vector Store", False),
    ("Prompt Caching", "Prompt Engineering", False),
    ("Kafka", "Kanban", False),
])
def test_req_016_similarity_rule(a, b, expected):
    assert svc.similar(svc.normalize(a), svc.normalize(b)) is expected


def test_req_016_update_refuses_an_other_name_another_entry_holds(db_session, rec):
    _rag(db_session, rec.id)
    svc.add_entry(db_session, NOW, title="Feature Store", recording_id=rec.id, definition="Ein Speicher für Merkmale.")
    with pytest.raises(svc.NameTaken):
        svc.update_entry(db_session, NOW, name="Feature Store", recording_id=rec.id, add_aliases=["rag"])


# --- criterion 9: at most three new entries per recording -----------------------------------------
def test_req_016_at_most_three_new_entries_per_recording_updates_unlimited(db_session, rec):
    for title in ("Kubernetes", "Data Mesh", "Feature Store"):
        svc.add_entry(db_session, NOW, title=title, recording_id=rec.id, definition="Ein Begriff.")
    with pytest.raises(svc.KnowledgeError, match=f"limit of 3 new entries for recording {rec.id} reached: "
                                                 "update existing entries instead"):
        _rag(db_session, rec.id)
    for _ in range(4):
        svc.update_entry(db_session, NOW, name="Kubernetes", recording_id=rec.id, from_conversations="Neu.")


@pytest.mark.parametrize("recording_id", [None, 999])
def test_req_016_writes_need_a_stored_recording(db_session, rec, recording_id):
    with pytest.raises(svc.KnowledgeError):
        _rag(db_session, recording_id)


def test_req_016_a_discarded_recording_is_no_source(db_session):
    rec = add_recording(db_session, 2, discarded_at=NOW)
    with pytest.raises(svc.KnowledgeError, match=f"no recording with id {rec.id}"):
        _rag(db_session, rec.id)


# --- criterion 10: rewrite as a whole, keep the old text ------------------------------------------
def test_req_016_update_rewrites_given_fields_and_keeps_the_old_text(db_session, rec):
    entry = _rag(db_session, rec.id)
    old = entry.from_conversations
    later = add_recording(db_session, 51)
    svc.update_entry(db_session, NOW, name="rag", recording_id=later.id, from_conversations="Neuer Stand.",
                     add_aliases=["Retrieval-Augmented Generation (RAG)"])
    db_session.refresh(entry)
    assert entry.from_conversations == "Neuer Stand." and entry.definition == RAG_DEF
    versions = db_session.scalars(select(TextVersion).where(TextVersion.kind == "knowledge")).all()
    assert [(v.ref, v.body) for v in versions] == [(f"{entry.id}:from_conversations", old)]
    row = svc.get_entry(db_session, entry.id)
    assert {s.recording_id for s in row.sources} == {rec.id, later.id}
    assert row.aliases == ["RAG", "Retrieval-Augmented Generation (RAG)"]


def test_req_016_update_of_an_unknown_name_is_refused(db_session, rec):
    with pytest.raises(svc.KnowledgeError, match="unknown entry"):
        svc.update_entry(db_session, NOW, name="Nichts", recording_id=rec.id, definition="x")


# --- criterion 11: nothing about people or the company --------------------------------------------
@pytest.mark.parametrize("field, value", [
    ("from_conversations", "Anna B. hat RAG bei [Firma] eingeführt."),
    ("from_conversations", "Laut anna b. ist das schnell."),
    ("from_claude", "Bei [Firma] läuft das anders."),
    ("definition", "Was Jochen meint."),
    ("title", "Methode nach Anna B."),
])
def test_req_016_texts_naming_a_person_or_the_company_are_refused(db_session, rec, field, value):
    db_session.add_all([ShortName(name_fp="a" * 64, surname_fp="b" * 64, short_name="Anna B."),
                        PersonProfile(name="Jochen")])
    db_session.commit()
    with pytest.raises(svc.NamesPeople, match="names a person or the company"):
        _rag(db_session, rec.id, **{field: value})


def test_req_016_general_knowledge_is_stored(db_session, rec):
    db_session.add(ShortName(name_fp="a" * 64, surname_fp="b" * 64, short_name="Anna B."))
    db_session.commit()
    entry = _rag(db_session, rec.id, from_claude="RAG verbindet ein Sprachmodell mit einer Suche in eigenen Dokumenten.")
    assert entry.id


# --- criterion 8: the list the model reads --------------------------------------------------------
def test_req_016_list_text_shows_all_names_and_counts_excluded(db_session, rec):
    _rag(db_session, rec.id)
    gone = svc.add_entry(db_session, NOW, title="Blockchain", recording_id=rec.id, definition="Eine Kette.")
    svc.delete(db_session, gone.id, exclude=True)
    text = svc.list_text(db_session)
    assert f"- Retrieval Augmented Generation (also: RAG): {RAG_DEF}" in text
    assert "Blockchain" not in text
    assert "(1 further titles are excluded by the owner: record nothing about them)" in text


# --- criterion 13: the owner corrects --------------------------------------------------------------
def test_req_016_owner_edits_a_text_and_the_old_one_is_kept(db_session, rec):
    entry = _rag(db_session, rec.id)
    svc.owner_update(db_session, NOW, entry.id, "from_claude", "Meine Fassung.")
    db_session.refresh(entry)
    assert entry.from_claude == "Meine Fassung." and entry.updated_by == "owner"
    assert db_session.scalar(select(TextVersion.ref)) == f"{entry.id}:from_claude"


def test_req_016_owner_names_follow_the_same_name_rule(db_session, rec):
    _rag(db_session, rec.id)
    other = svc.add_entry(db_session, NOW, title="Feature Store", recording_id=rec.id, definition="Ein Speicher.")
    with pytest.raises(svc.NameTaken):
        svc.owner_update(db_session, NOW, other.id, "title", "RAG")
    with pytest.raises(svc.NameTaken):
        svc.owner_update(db_session, NOW, other.id, "aliases", "Merkmalspeicher\nrag")
    svc.owner_update(db_session, NOW, other.id, "aliases", "Merkmalspeicher, Feature-Store-Plattform")
    assert svc.get_entry(db_session, other.id).aliases == ["Merkmalspeicher", "Feature-Store-Plattform"]


def test_req_016_a_later_run_may_rewrite_the_owners_text(db_session, rec):
    entry = _rag(db_session, rec.id)
    svc.owner_update(db_session, NOW, entry.id, "from_claude", "Meine Fassung.")
    svc.update_entry(db_session, NOW, name="RAG", recording_id=rec.id, from_claude="Claudes neue Fassung.")
    bodies = db_session.scalars(select(TextVersion.body).order_by(TextVersion.id)).all()
    assert "Meine Fassung." in bodies


# --- criterion 14: merge ---------------------------------------------------------------------------
def test_req_016_merge_moves_names_sources_and_texts(db_session, rec):
    a = _rag(db_session, rec.id)
    other_rec = add_recording(db_session, 7)
    b = svc.add_entry(db_session, NOW, title="RAG-Architektur", aliases=["RAG-Pipeline"], recording_id=other_rec.id,
                      definition="Aufbau einer RAG-Lösung.", from_conversations="Zwei Stufen.", allow_similar=True)
    svc.merge(db_session, NOW, b.id, a.id)
    row = svc.get_entry(db_session, a.id)
    assert row.aliases == ["RAG", "RAG-Architektur", "RAG-Pipeline"]
    assert {s.recording_id for s in row.sources} == {rec.id, other_rec.id}
    assert row.entry.from_conversations.endswith("\n\nZwei Stufen.") and row.entry.updated_by == "owner"
    assert db_session.get(KnowledgeEntry, b.id) is None
    assert db_session.scalars(select(KnowledgeAlias).where(KnowledgeAlias.entry_id == b.id)).all() == []


def test_req_016_merge_cuts_at_the_limit_and_keeps_the_full_text(db_session, rec):
    a = _rag(db_session, rec.id, definition="a" * 250)
    b = svc.add_entry(db_session, NOW, title="RAG Pipeline", recording_id=rec.id, definition="b" * 250,
                      allow_similar=True)
    svc.merge(db_session, NOW, b.id, a.id)
    db_session.refresh(a)
    assert len(a.definition) == 300 and a.definition.endswith("…")
    assert "a" * 250 + "\n\n" + "b" * 250 in db_session.scalars(select(TextVersion.body)).all()


# --- criterion 15: delete and exclude -------------------------------------------------------------
def test_req_016_delete_removes_entry_names_and_sources(db_session, rec):
    entry = _rag(db_session, rec.id)
    assert svc.delete(db_session, entry.id) == "Retrieval Augmented Generation"
    assert db_session.scalars(select(KnowledgeAlias)).all() == []
    assert db_session.scalars(select(KnowledgeSource)).all() == []
    assert _rag(db_session, rec.id).id  # not excluded: it may come again


@pytest.mark.parametrize("title", ["Blockchain", "blockchain", "Blockchain-Technologie"])
def test_req_016_an_excluded_title_is_refused_even_with_allow_similar(db_session, rec, title):
    entry = svc.add_entry(db_session, NOW, title="Blockchain", recording_id=rec.id, definition="Eine Kette.")
    svc.delete(db_session, entry.id, exclude=True)
    with pytest.raises(svc.Excluded, match="excluded by the owner: record nothing about it"):
        svc.add_entry(db_session, NOW, title=title, recording_id=rec.id, definition="x", allow_similar=True)


def test_req_016_a_released_title_can_come_again(db_session, rec):
    entry = svc.add_entry(db_session, NOW, title="Blockchain", recording_id=rec.id, definition="Eine Kette.")
    svc.delete(db_session, entry.id, exclude=True)
    [excluded] = svc.excluded_titles(db_session)
    assert svc.release(db_session, excluded.id)
    assert svc.add_entry(db_session, NOW, title="Blockchain", recording_id=rec.id, definition="Eine Kette.").id


# --- criterion 12: list and search ----------------------------------------------------------------
@pytest.mark.parametrize("query, titles", [
    ("", ["Feature Store", "Retrieval Augmented Generation"]),
    ("rag", ["Retrieval Augmented Generation"]),
    ("SPEICHER", ["Feature Store"]),
    ("qualität der suche", ["Retrieval Augmented Generation"]),
    ("nichts", []),
])
def test_req_016_list_is_a_to_z_and_searches_names_and_texts(db_session, rec, query, titles):
    _rag(db_session, rec.id)
    svc.add_entry(db_session, NOW, title="Feature Store", recording_id=rec.id, definition="Ein Speicher für Merkmale.")
    assert [row.entry.title for row, _ in svc.list_entries(db_session, query)] == titles


# --- criteria 2 and 17: marker and catch-up -------------------------------------------------------
def test_req_016_mark_done_sets_the_marker_once(db_session, rec):
    assert svc.mark_done(db_session, NOW, rec.id) and not svc.mark_done(db_session, NOW, rec.id)


def test_req_016_catchup_counts_older_unread_recordings_and_starts_and_stops(db_session):
    lookback_start = NOW - dt.timedelta(days=7)
    old = [add_recording(db_session, i, started=NOW - dt.timedelta(days=30 - i), duration_ms=1_800_000)
           for i in range(3)]
    add_recording(db_session, 10, started=NOW - dt.timedelta(days=20), discarded_at=NOW)
    add_recording(db_session, 11, started=NOW - dt.timedelta(days=1))
    svc.mark_done(db_session, NOW, old[0].id)
    status = svc.catchup_status(db_session, lookback_start)
    assert (status.running, status.remaining, status.hours) == (False, 2, 1.0)
    assert svc.catchup_ids(db_session, lookback_start, 5) == [old[1].id, old[2].id]
    assert svc.set_catchup(db_session, NOW, "start") and not svc.set_catchup(db_session, NOW, "start")
    assert svc.catchup_running(db_session)
    assert svc.set_catchup(db_session, NOW, "stop") and not svc.catchup_running(db_session)
