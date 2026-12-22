"""Which recordings are documentation (REQ-017 criteria 1 to 7): waiting, "#doku", the owner's choice, the runs."""
import dataclasses
import datetime as dt

import pytest
from sqlalchemy import select

import documentation_intake as intake
import knowledge_service
import recording_service
from analysis_service import Settings, pick_recordings
from config import load_config
from database import Document, Recording, Segment
from documentation_run import pick_recordings as pick_documentation
from import_service import run_import
from knowledge_run import pick_recordings as pick_knowledge
from sync_job import SyncJob
from tests.helpers import add_recording
from tests.test_import_service import NOW, FakeClient, raw_seg

SETTINGS = Settings(stability_minutes=10, lookback_days=7, max_recordings=5, max_requests=40)
START = NOW - dt.timedelta(hours=2)
HOUR = dt.timedelta(hours=1)


@pytest.fixture(autouse=True)
def recent_start(monkeypatch):
    """The fake client's recordings started two hours before NOW, inside the look-back window."""
    monkeypatch.setattr("tests.test_import_service.START_MS", int(START.timestamp() * 1000))


def client_with(speakers=("Dennis Winter",), title="Notiz"):
    client = FakeClient()
    client.add(title=title, segments=[raw_seg(s, f"Satz {i}", i * 1000, i * 1000 + 900)
                                      for i, s in enumerate(list(speakers) * 3)])
    client.duration_ms = 3000
    return client


def do_import(session_factory, client, now=NOW, solo_hours=24, **kwargs):
    return run_import(session_factory, client, lambda: now, solo_hours=solo_hours, **kwargs)


def only(session):
    return session.scalars(select(Recording)).one()


def titles(session):
    return [d.title for d in session.scalars(select(Document).order_by(Document.id))]


# --- criteria 1 and 3: a solo recording waits, then it is analysed ----------------------------------
def test_req_017_a_solo_recording_waits_and_is_analysed_after_the_time(session_factory):
    do_import(session_factory, client_with())
    with session_factory() as s:
        rec = only(s)
        assert rec.purpose == "ask" and rec.verified_at is not None  # import and verification do not wait
        assert pick_recordings(s, NOW + dt.timedelta(minutes=20), SETTINGS) == []
        assert pick_recordings(s, NOW + 23.9 * HOUR, SETTINGS) == []
        assert pick_recordings(s, NOW + 24.1 * HOUR, SETTINGS) == [rec.id]
        assert (rec.purpose, rec.decided_by) == ("", "timeout")


def test_req_017_several_speakers_do_not_wait(session_factory):
    do_import(session_factory, client_with(("Dennis", "Anna")))
    with session_factory() as s:
        assert only(s).purpose == ""
        assert pick_recordings(s, NOW + dt.timedelta(minutes=20), SETTINGS) == [only(s).id]


def test_req_017_a_released_recording_is_never_too_old_for_the_analysis(session_factory):
    with session_factory() as s:
        rec = add_recording(s, 1, started=NOW - dt.timedelta(days=6.5), purpose="ask", decide_by=NOW + 24 * HOUR)
        old = add_recording(s, 2, started=NOW - dt.timedelta(days=7.5))
        found = pick_recordings(s, NOW + 25 * HOUR, SETTINGS)
        assert found == [rec.id] and old.id not in found


def test_req_017_a_solo_recording_is_imported_without_waiting_for_a_name(session_factory):
    stats = do_import(session_factory, client_with(("Speaker 1",)), min_named_percent=60)
    assert (stats.imported, stats.waiting_for_names) == (1, 0)


@pytest.mark.parametrize("overrides, hours", [
    ({"anthropic_api_key": "sk-test"}, 24),
    ({"anthropic_api_key": "sk-test", "solo_decision_hours": 4}, 4),
    ({"anthropic_api_key": "sk-test", "documentation_enabled": False}, None),
    ({"anthropic_api_key": ""}, None),
])
def test_req_017_the_cycle_passes_the_waiting_time_only_when_the_run_is_on(session_factory, monkeypatch, overrides,
                                                                           hours):
    seen = []
    monkeypatch.setattr("sync_job.run_import", lambda *a, **k: seen.append(a[-1]))
    monkeypatch.setattr("sync_job.run_deletion", lambda *a, **k: None)
    monkeypatch.setattr(SyncJob, "check_token", lambda self: None)
    cfg = dataclasses.replace(load_config(), **overrides)
    SyncJob(cfg, None, session_factory, notifier=lambda *a: True, now_fn=lambda: NOW).run()
    assert seen == [hours]


def test_req_017_nothing_waits_while_the_run_is_off(session_factory):
    do_import(session_factory, client_with(), solo_hours=None)
    with session_factory() as s:
        assert only(s).purpose == ""
        only(s).purpose, only(s).decide_by = "ask", NOW + 24 * HOUR  # from before it was switched off
        s.commit()
        off = dataclasses.replace(SETTINGS, hold_solo=False)
        assert pick_recordings(s, NOW + dt.timedelta(minutes=20), off) == [only(s).id]


# --- criteria 4 and 5: "#doku" in the title ---------------------------------------------------------
@pytest.mark.parametrize("title, expected", [
    ("#doku Übergabe CRM", "Übergabe CRM"),
    ("  #Doku:  Übergabe   CRM ", "Übergabe CRM"),
    ("#doku", ""),
    ("#DOKU   ", ""),
    ("#dokumente sortieren", None),
    ("Meine #doku", None),
    ("", None),
])
def test_req_017_the_mark_in_the_title(title, expected):
    assert intake.marked_title(title) == expected


@pytest.mark.parametrize("speakers", [("Dennis",), ("Dennis", "Anna")])
def test_req_017_the_mark_makes_a_recording_documentation_at_once(session_factory, speakers):
    do_import(session_factory, client_with(speakers, "#doku Übergabe CRM"))
    with session_factory() as s:
        rec = only(s)
        assert (rec.purpose, rec.decided_by, titles(s)) == ("documentation", "title", ["Übergabe CRM"])
        assert pick_documentation(s, NOW + dt.timedelta(minutes=20), SETTINGS) == [rec.id]


def test_req_017_titles_match_without_case_and_spaces(session_factory):
    client = client_with(title="#doku Übergabe CRM")
    client.recordings["r2"] = {**client.recordings["r1"], "title": "#Doku  übergabe  crm"}
    do_import(session_factory, client)
    with session_factory() as s:
        assert titles(s) == ["Übergabe CRM"]
        assert {r.document_id for r in s.scalars(select(Recording))} == {1}


def test_req_017_the_mark_alone_waits_without_a_limit(session_factory):
    do_import(session_factory, client_with(title="#doku"))
    with session_factory() as s:
        assert pick_recordings(s, NOW + 100 * HOUR, SETTINGS) == []
        [row] = intake.waiting(s, NOW + 100 * HOUR)
        assert row.hours_left is None and titles(s) == []


def test_req_017_a_marked_recording_with_unnamed_speakers_still_waits_for_names(session_factory):
    stats = do_import(session_factory, client_with(("Speaker 1", "Speaker 2"), "#doku X1"), min_named_percent=60)
    assert stats.waiting_for_names == 1


def test_req_017_a_rename_at_plaud_counts_while_the_recording_waits(session_factory):
    client = client_with()
    do_import(session_factory, client)
    client.recordings["r1"]["title"] = "#doku Übergabe CRM"
    do_import(session_factory, client, NOW + dt.timedelta(minutes=10))
    with session_factory() as s:
        assert only(s).purpose == "documentation" and titles(s) == ["Übergabe CRM"]


@pytest.mark.parametrize("state", [{"decided_by": "owner"}, {"analyzed_at": NOW}])
def test_req_017_a_title_never_overrules_the_owner_or_a_finished_analysis(session_factory, state):
    client = client_with()
    do_import(session_factory, client)
    with session_factory() as s:
        rec = only(s)
        rec.purpose = ""
        for name, value in state.items():
            setattr(rec, name, value)
        s.commit()
    client.recordings["r1"]["title"] = "#doku Übergabe CRM"
    do_import(session_factory, client, NOW + dt.timedelta(minutes=10))
    with session_factory() as s:
        assert only(s).purpose == "" and titles(s) == []


# --- criteria 2 and 6: the owner decides ------------------------------------------------------------
def test_req_017_the_waiting_list_shows_the_time_left(db_session):
    add_recording(db_session, 1, purpose="ask", decide_by=NOW + 5.5 * HOUR)
    add_recording(db_session, 2, purpose="ask", decide_by=NOW - HOUR)  # the next analysis run takes it
    add_recording(db_session, 3, purpose="ask", decide_by=NOW + HOUR, discarded_at=NOW)
    add_recording(db_session, 4)
    assert [r.hours_left for r in intake.waiting(db_session, NOW)] == [6]
    assert intake.waiting_count(db_session, NOW) == 1


def test_req_017_the_owner_picks_a_document_or_the_ordinary_analysis(db_session):
    a, b, c = (add_recording(db_session, i, started=START, purpose="ask", decide_by=NOW + 24 * HOUR).id for i in range(3))
    doc = intake.make_documentation(db_session, NOW, a, title=" Übergabe  CRM ")
    assert intake.make_documentation(db_session, NOW, b, document_id=doc.id).id == doc.id
    intake.make_conversation(db_session, NOW, c)
    assert doc.title == "Übergabe CRM" and pick_recordings(db_session, NOW, SETTINGS) == [c]
    assert [db_session.get(Recording, i).decided_by for i in (a, b, c)] == ["owner"] * 3


def test_req_017_an_analysed_recording_with_several_speakers_can_become_documentation(db_session):
    rec = add_recording(db_session, 1, analyzed_at=START)
    intake.make_documentation(db_session, NOW, rec.id, title="Übergabe")
    assert pick_documentation(db_session, NOW, SETTINGS) == [rec.id]


@pytest.mark.parametrize("change", [
    lambda s, i: intake.make_documentation(s, NOW, i, title="Andere"),
    lambda s, i: intake.make_conversation(s, NOW, i),
])
def test_req_017_a_recording_that_is_worked_in_stays_in_its_document(db_session, change):
    rec = add_recording(db_session, 1)
    intake.make_documentation(db_session, NOW, rec.id, title="Übergabe")
    rec.documented_at = NOW
    db_session.commit()
    with pytest.raises(intake.IntakeError):
        change(db_session, rec.id)
    assert rec.purpose == "documentation" and titles(db_session) == ["Übergabe"]


@pytest.mark.parametrize("values", [{}, {"document_id": 99}, {"title": "x" * 121}])
def test_req_017_a_document_must_be_named(db_session, values):
    rec = add_recording(db_session, 1)
    with pytest.raises(intake.IntakeError):
        intake.make_documentation(db_session, NOW, rec.id, **values)


# --- criterion 7: documentation stays out of the other runs -----------------------------------------
@pytest.mark.parametrize("purpose", ["documentation", "ask"])
def test_req_017_the_other_runs_leave_it_alone(db_session, purpose):
    add_recording(db_session, 1, started=START, purpose=purpose)
    add_recording(db_session, 2, started=START, purpose=purpose, analyzed_at=NOW)
    add_recording(db_session, 3, started=NOW - dt.timedelta(days=30), purpose=purpose)
    knowledge_service.set_catchup(db_session, NOW, "start")
    assert pick_recordings(db_session, NOW, SETTINGS) == [] and pick_knowledge(db_session, NOW, SETTINGS) == []
    assert knowledge_service.catchup_status(db_session, NOW - dt.timedelta(days=7)).remaining == 0


@pytest.mark.parametrize("purpose, listed", [("", True), ("ask", False), ("documentation", False)])
def test_req_017_the_list_of_unanalyzed_recordings_leaves_it_out(db_session, purpose, listed):
    add_recording(db_session, 1, started=START, purpose=purpose)
    assert bool(recording_service.list_recordings(db_session, NOW, 10, unanalyzed_only=True).rows) is listed
    assert recording_service.list_recordings(db_session, NOW, 10).rows
