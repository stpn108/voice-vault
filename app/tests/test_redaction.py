"""The company name and surnames are kept out of the database (REQ-012, REQ-015, D-082, D-088, D-089).

The examples use an invented company, "Mühlental Bank", and invented people. The real names are never written into
the repository.
"""
import datetime as dt
import json
import logging

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

import config
import glossary_admin
import mcp_tools
import person_service
import redaction
import redaction_admin
import todo_service as svc
import webapp
from database import (Base, Document, DocumentChapter, DocumentQuestion, ExcludedPerson, GlossaryAlias,
                      GlossarySuggestion, GlossaryTerm, KnowledgeAlias, KnowledgeEntry, KnowledgeExcluded, PersonMapNode, PersonProfile, PersonTopicHidden,
                      PersonTopicNote, Recording, Segment, ShortName, Todo, TodoEvent, Topic)
from import_service import ImportStats, import_recording, run_import, speakers_named_enough
from llm_client import SYSTEM_PROMPT
from tests.helpers import add_recording
from tests.test_import_service import FakeClient, raw_seg

NOW = dt.datetime(2026, 12, 2, 9, 0, tzinfo=dt.timezone.utc)
TERMS = ("Mühlental Bank Digital", "Mühlental Bank", "MTB", "MTBD")
KEY = "k" * 40
BOTH = redaction.Settings(TERMS, KEY)
COMPANY = redaction.Settings(TERMS, "")
NAMES = redaction.Settings((), KEY)


def all_text(session) -> str:
    """Every string stored in any table, to prove a name is nowhere."""
    found = []
    for table in Base.metadata.sorted_tables:
        for row in session.execute(table.select()):
            found += [str(v) for v in row if isinstance(v, str)]
    return "\n".join(found)


# --- configuration (REQ-012 criterion 1, REQ-015 criterion 2) -----------------------------------------------
def test_req_012_the_terms_come_from_env_separated_by_semicolons(monkeypatch):
    monkeypatch.setenv("REDACT_TERMS", " Mühlental Bank Digital ; Mühlental  Bank;MTB;MTBD; ")
    assert config.load_config().redact_terms == TERMS
    monkeypatch.setenv("REDACT_TERMS", "")
    assert config.load_config().redact_terms == ()


def test_req_012_a_too_short_entry_stops_the_start_and_names_its_position_not_its_text(monkeypatch):
    monkeypatch.setenv("REDACT_TERMS", "Mühlental Bank;Q")
    with pytest.raises(config.ConfigError) as error:
        config.load_config()
    assert "entry 2" in str(error.value) and "Q" not in str(error.value).replace("REDACT", "")


def test_req_015_a_short_key_stops_the_start(monkeypatch):
    monkeypatch.setenv("REDACT_KEY", "short")
    with pytest.raises(config.ConfigError, match="REDACT_KEY must have at least 32 characters"):
        config.load_config()
    monkeypatch.setenv("REDACT_KEY", KEY)
    assert config.load_config().redact_key == KEY


@pytest.mark.parametrize("found, lines", [
    (BOTH, ["Redaction on service=app terms=4"]),
    (redaction.Settings(), ["Redaction off service=app", "Surname shortening off: REDACT_KEY missing service=app"]),
])
def test_req_012_the_start_logs_only_the_number_of_terms(caplog, found, lines):
    with caplog.at_level(logging.INFO, logger="redaction"):
        redaction.log_status(found, "app")
    assert [r.getMessage() for r in caplog.records] == lines
    assert "Mühlental" not in caplog.text


# --- the company (REQ-012) ----------------------------------------------------------------------------------
@pytest.mark.parametrize("text, stored", [
    ("MUEHLENTAL BANK", "[Firma]"),
    ("Muhlental-Bank", "[Firma]"),
    ("Mühlentalbank", "[Firma]"),
    ("der Mühlental Banks", "der [Firma]"),
    ("Mühlental Bank Digital", "[Firma]"),
    ("M.T.B.", "[Firma]"),
    ("M T B", "[Firma]"),
    ("mtb", "[Firma]"),
    ("MTB-Team", "[Firma]-Team"),
    ("info@muehlental-bank.de", "info@[Firma].de"),
    ("Termin bei MTB.", "Termin bei [Firma]."),
    ("Mühlental", "Mühlental"),
    ("Bank", "Bank"),
    ("MTBF", "MTBF"),
])
def test_req_012_variants_are_found(db_session, text, stored):
    assert redaction.Redactor(db_session, COMPANY).text(text) == stored


def test_req_012_without_terms_and_key_nothing_changes(db_session):
    redactor = redaction.Redactor(db_session, redaction.Settings())
    assert not redactor.active and redactor.text("Mühlental Bank, Anna Becker") == "Mühlental Bank, Anna Becker"
    assert redactor.name("Anna Becker") == "Anna Becker"


def company_recording(client, title="MTB Quartalsplanung"):
    client.add(title=title, summary="Termin bei Mühlental Bank Digital",
               segments=[raw_seg("Speaker 1", "die mühlental-bank macht das", 0, 900),
                         raw_seg("Speaker 2", "gut", 1000, 1900)])


def test_req_012_the_import_replaces_before_it_stores(session_factory):
    client = FakeClient()
    company_recording(client)
    run_import(session_factory, client, lambda: NOW, privacy=COMPANY)
    with session_factory() as s:
        rec = s.scalar(select(Recording))
        assert (rec.title, rec.summary) == ("[Firma] Quartalsplanung", "Termin bei [Firma]")
        assert s.scalars(select(Segment.text).order_by(Segment.idx)).all() == ["die [Firma] macht das", "gut"]
        assert "ühlental" not in all_text(s)


def test_req_012_secret_is_checked_on_the_original_title(session_factory):
    client = FakeClient()
    company_recording(client, title="#secret MTB")
    stats = run_import(session_factory, client, lambda: NOW, privacy=COMPANY)
    with session_factory() as s:
        assert s.scalar(select(Recording)) is None
    assert stats.secret == 1


def test_req_012_verification_and_deletion_work_on_the_replaced_text(session_factory):
    client = FakeClient()
    company_recording(client)
    stats = run_import(session_factory, client, lambda: NOW, privacy=BOTH)
    assert (stats.imported, stats.verified) == (1, 1) and stats.confirmed == {"r1"}
    again = run_import(session_factory, client, lambda: NOW, privacy=BOTH)
    assert (again.unchanged, again.updated, again.imported) == (1, 0, 0) and again.confirmed == {"r1"}


def tool(session, name, arguments, privacy=BOTH):
    result = mcp_tools.call_tool(session, name, arguments, NOW, 10, privacy)
    assert not result.get("isError"), result
    return result


def test_req_012_claude_writes_the_placeholder_too(db_session):
    tool(db_session, "add_todo", {"title": "Rückmeldung an Mühlental Bank", "detail": "MTB fragt", "topic": "MTB-Projekt"})
    todo = db_session.scalar(select(Todo))
    assert (todo.title, todo.detail) == ("Rückmeldung an [Firma]", "[Firma] fragt")
    assert db_session.scalar(select(Topic.name)) == "[Firma]-Projekt"


def test_req_012_a_glossary_entry_cannot_bring_the_name_back(db_session):
    glossary_admin.add_term(db_session, "Mühlental Bank", aliases="Mühlenthal Bang")
    tool(db_session, "add_todo", {"title": "Mail an Mühlenthal Bang"})
    assert db_session.scalar(select(Todo.title)) == "Mail an [Firma]"


def test_req_012_and_req_015_the_routine_knows_the_placeholders():
    rule = SYSTEM_PROMPT[SYSTEM_PROMPT.index("\n1c. "):SYSTEM_PROMPT.index("\n2. ")]
    assert '"[Firma]"' in rule and '"Anna B."' in rule and "never" in rule and "guess" in rule


# --- surnames (REQ-015) -------------------------------------------------------------------------------------
def test_req_015_the_first_person_keeps_the_shortest_form(db_session):
    redactor = redaction.Redactor(db_session, NAMES)
    names = ["Anna Becker", "Anna Braun", "Anna Brandt", "Bernd Becker"]
    assert [redactor.name(n) for n in names] == ["Anna B.", "Anna Br.", "Anna Bra.", "Bernd B."]
    db_session.commit()
    later = redaction.Redactor(db_session, NAMES)
    assert later.name("anna  becker") == "Anna B." and later.name("Anna Braun") == "Anna Br."


@pytest.mark.parametrize("name, short", [
    ("Anna", "Anna"),
    ("Speaker 2", "Speaker 2"),
    ("Unbekannt 3", "Unbekannt 3"),
    ("Eva Müller-Lüdenscheidt", "Eva M."),
    ("Ludwig van Beethoven", "Ludwig van B."),
    ("Anna B.", "Anna B."),
])
def test_req_015_which_names_are_shortened_and_how(db_session, name, short):
    assert redaction.Redactor(db_session, NAMES).name(name) == short


def test_req_015_the_full_surname_is_never_stored_a_number_follows(db_session):
    redactor = redaction.Redactor(db_session, NAMES)
    names = ("Anna Becker", "Anna Be", "Anna Bx", "Anna Bxy")
    assert [redactor.name(n) for n in names] == ["Anna B.", "Anna B. 2", "Anna B. 3", "Anna Bx."]


def test_req_015_only_fingerprints_are_kept(db_session):
    redaction.Redactor(db_session, NAMES).name("Anna Becker")
    db_session.commit()
    row = db_session.scalar(select(ShortName))
    assert row.short_name == "Anna B." and len(row.name_fp) == len(row.surname_fp) == 64 and row.name_fp != row.surname_fp
    assert "Becker" not in all_text(db_session) and "becker" not in all_text(db_session)


def speaker_recording(client, summary="Anna Becker stellt vor, Frau Becker fragt nach"):
    client.add(summary=summary, title="Abstimmung mit Anna Becker",
               segments=[raw_seg("Anna Becker", "Hallo, hier ist Anna Becker", 0, 900),
                         raw_seg("Speaker 2", "Danke, Frau Becker.", 1000, 1900)])


def test_req_015_speaker_labels_and_texts_are_shortened_at_the_import(session_factory):
    client = FakeClient()
    speaker_recording(client)
    stats = run_import(session_factory, client, lambda: NOW, privacy=NAMES)
    with session_factory() as s:
        rec = s.scalar(select(Recording))
        assert (rec.title, rec.summary) == ("Abstimmung mit Anna B.", "Anna B. stellt vor, Frau B. fragt nach")
        segments = s.execute(select(Segment.speaker, Segment.text).order_by(Segment.idx)).all()
        assert [tuple(row) for row in segments] == [("Anna B.", "Hallo, hier ist Anna B."), ("Speaker 2", "Danke, Frau B.")]
        assert "Becker" not in all_text(s)
    assert stats.verified == 1


def test_req_015_a_short_name_counts_as_named():
    assert speakers_named_enough([{"speaker": "Anna B.", "text": "x"}, {"speaker": "Speaker 2", "text": "y"}], 50)


def test_req_015_known_people_are_found_in_texts_where_they_do_not_speak(session_factory):
    client = FakeClient()
    speaker_recording(client)
    client.add("r2", title="Planung", summary="Wir warten auf Becker und auf Anna Becker.",
               segments=[raw_seg("Jochen Rill", "Beckers Zahlen fehlen, klein und Klein", 0, 900)])
    run_import(session_factory, client, lambda: NOW, privacy=NAMES)
    with session_factory() as s:
        rec = s.scalar(select(Recording).where(Recording.plaud_id == "r2"))
        assert rec.summary == "Wir warten auf B. und auf Anna B."
        assert s.scalar(select(Segment.text).where(Segment.recording_id == rec.id)) == "B. Zahlen fehlen, klein und Klein"


def test_req_015_without_the_key_names_stay_as_plaud_sends_them(session_factory):
    client = FakeClient()
    speaker_recording(client)
    run_import(session_factory, client, lambda: NOW, privacy=COMPANY)
    with session_factory() as s:
        assert s.scalar(select(Segment.speaker).order_by(Segment.idx)) == "Anna Becker"
        assert s.scalar(select(ShortName)) is None


def test_req_015_claude_writes_short_forms_after_the_glossary(db_session):
    redaction.Redactor(db_session, NAMES).name("Anna Becker")
    glossary_admin.add_term(db_session, "Anna Becker", aliases="Ana Becker")
    tool(db_session, "add_todo", {"title": "Ana Becker anrufen", "people": ["Ana Becker"]})
    todo = db_session.scalar(select(Todo))
    assert (todo.title, todo.people) == ("Anna B. anrufen", "Anna B.")
    tool(db_session, "update_person", {"name": "Anna Becker", "role": "Leitung, Vertretung von Frau Becker"})
    profile = db_session.scalar(select(PersonProfile))
    assert (profile.name, profile.role) == ("Anna B.", "Leitung, Vertretung von Frau B.")


def test_req_015_a_person_named_for_the_first_time_in_a_call_is_shortened_in_its_texts_too(db_session):
    tool(db_session, "add_todo", {"title": "Bernd Becker anrufen", "detail": "Herr Becker wartet", "people": ["Bernd Becker"]})
    todo = db_session.scalar(select(Todo))
    assert (todo.title, todo.detail, todo.people) == ("Bernd B. anrufen", "Herr B. wartet", "Bernd B.")


# --- what the owner types (REQ-012 criterion 8, REQ-015 criterion 6) ----------------------------------------
@pytest.fixture
def client(session_factory, monkeypatch):
    monkeypatch.setenv("REDACT_TERMS", ";".join(TERMS))
    monkeypatch.setenv("REDACT_KEY", KEY)

    def override():
        with session_factory() as session:
            yield session

    webapp.app.dependency_overrides[webapp.get_session] = override
    yield TestClient(webapp.app, base_url="http://localhost")
    webapp.app.dependency_overrides.clear()


def csrf(client) -> str:
    html = client.get("/admin").text
    start = html.index('data-csrf="') + len('data-csrf="')
    return html[start:html.index('"', start)]


def test_req_012_and_req_015_what_the_owner_types_is_replaced(client, session_factory):
    token = csrf(client)
    response = client.post("/todos", data={"title": "Call mit MTB und Anna Becker", "person": "Anna Becker",
                                           "topic": "Mühlental Bank", "csrf": token}, follow_redirects=False)
    assert response.status_code == 303
    with session_factory() as s:
        todo = s.scalar(select(Todo))
        assert (todo.title, todo.people, s.scalar(select(Topic.name))) == ("Call mit [Firma] und Anna B.", "Anna B.", "[Firma]")
        todo_id = todo.id
    client.post(f"/todos/{todo_id}", data={"title": "Anna Becker anrufen", "detail": "wegen MTB", "status": "open",
                                           "people": ["Anna Becker", "Bernd Becker"], "csrf": token})
    client.post("/person/profile", data={"name": "Anna B.", "field": "role", "value": "Teamleitung bei MTB", "csrf": token})
    with session_factory() as s:
        todo = s.get(Todo, todo_id)
        assert (todo.title, todo.detail, todo.people) == ("Anna B. anrufen", "wegen [Firma]", "Anna B.\nBernd B.")
        assert s.scalar(select(PersonProfile.role)) == "Teamleitung bei [Firma]"
        assert "Becker" not in all_text(s) and "ühlental" not in all_text(s)


def test_req_015_renaming_a_person_to_a_full_name_stores_the_short_form(client, session_factory):
    with session_factory() as s:
        svc.create_todo(s, NOW, title="Rückruf", actor="owner", people=["Anna"])
    client.post("/admin/people/rename", data={"old": "Anna", "new": "Anna Becker", "csrf": csrf(client)})
    with session_factory() as s:
        assert s.scalar(select(Todo.people)) == "Anna B."


# --- cleaning the data stored before (REQ-012 criterion 9, REQ-015 criterion 7) -----------------------------
@pytest.fixture
def old_data(session_factory):
    """Data stored before the redaction was switched on: full names and the company everywhere."""
    with session_factory() as s:
        first = add_recording(s, 1, started=NOW - dt.timedelta(days=9), segments=2, title="MTB mit Anna Becker",
                              summary="Anna Braun und Frau Becker bei Mühlental Bank")
        second = add_recording(s, 2, started=NOW - dt.timedelta(days=5), segments=2, title="Planung", summary="Anna Brandt kommt")
        labels = {first.id: ["Anna Becker", "Anna Braun"], second.id: ["Anna Brandt", "Speaker 1"]}
        for seg in s.scalars(select(Segment)).all():
            seg.speaker = labels[seg.recording_id][seg.idx]
            seg.text = "Frau Becker zu MTB"
        s.commit()
        todo = svc.create_todo(s, NOW, title="Anna Becker anrufen", actor="owner", people=["Anna Becker", "Eve Schmidt"],
                               detail="wegen Mühlental Bank", topic="MTB Strategie")
        svc.update_todo(s, NOW, todo.id, actor="owner", note="'Anna Becker' renamed", people=["Anna Becker"])
        svc.get_or_create_topic(s, "[Firma] Strategie")
        person_service.update_profile(s, NOW, "Anna Becker", actor="owner", role="Leitung bei MTB")
        person_service.set_topic_note(s, NOW, "Anna Becker", "MTB Strategie", "Frau Becker treibt das", actor="owner")
        s.add_all([ExcludedPerson(name="Eve Schmidt"), PersonTopicHidden(person="anna becker", topic_id=1),
                   PersonMapNode(person="anna becker", node_key="t1", x=1, y=1)])
        glossary_admin.add_term(s, "Anna Becker", aliases="Ana Becker")
        glossary_admin.add_term(s, "Mühlental Bank", aliases="Mühlenthal Bang")
        glossary_admin.add_term(s, "Prokura")
        s.add(GlossarySuggestion(wrong="Becka", right="Becker", source="test"))
        core = KnowledgeEntry(title="Kernbankensystem", definition="Bei Mühlental Bank das zentrale System",
                              from_conversations="Frau Becker erklärte es", from_claude="Auch MTB nutzt eins")
        s.add_all([core, KnowledgeEntry(title="Mühlental Bank Datenplattform"), KnowledgeEntry(title="MTB Datenplattform"),
                   KnowledgeExcluded(title="Mühlental Bank Intern")])
        s.flush()
        s.add_all([KnowledgeAlias(entry_id=core.id, alias="MTB Kernbank"),
                   KnowledgeAlias(entry_id=core.id, alias="Mühlental Bank Kernbank")])
        s.commit()


def test_req_015_the_cleanup_gives_short_forms_in_the_order_people_first_appeared(session_factory, old_data):
    with session_factory() as s:
        redaction_admin.cleanup(s, BOTH, apply=True)
    with session_factory() as s:
        shorts = dict(s.execute(select(ShortName.id, ShortName.short_name)).all())
        assert list(shorts.values())[:3] == ["Anna B.", "Anna Br.", "Anna Bra."]
        assert s.scalars(select(Segment.speaker).order_by(Segment.recording_id, Segment.idx)).all() == \
            ["Anna B.", "Anna Br.", "Anna Bra.", "Speaker 1"]


def test_req_012_and_req_015_the_cleanup_rewrites_every_table(session_factory, old_data):
    with session_factory() as s:
        counts = redaction_admin.cleanup(s, BOTH, apply=True)
    assert counts["recordings"] == 2 and counts["segments"] == 4 and counts["todos"] == 1 and counts["glossary"] >= 3
    with session_factory() as s:
        rec = s.scalar(select(Recording).where(Recording.plaud_id == "p1"))
        assert (rec.title, rec.summary) == ("[Firma] mit Anna B.", "Anna Br. und Frau B. bei [Firma]")
        todo = s.scalar(select(Todo))
        assert (todo.title, todo.detail, todo.people) == ("Anna B. anrufen", "wegen [Firma]", "Anna B.")
        for event in s.scalars(select(TodoEvent)):
            json.loads(event.before_json), json.loads(event.after_json)
        assert s.scalar(select(PersonProfile.name)) == "Anna B." and s.scalar(select(PersonProfile.role)) == "Leitung bei [Firma]"
        assert s.scalar(select(PersonTopicNote.person)) == "anna b." and s.scalar(select(PersonTopicNote.note)) == "Frau B. treibt das"
        assert (s.scalar(select(PersonTopicHidden.person)), s.scalar(select(PersonMapNode.person))) == ("anna b.", "anna b.")
        assert s.scalars(select(ExcludedPerson.name)).all() == ["Eve S."]
        assert sorted(s.scalars(select(Topic.name))) == ["[Firma] Strategie", "[Firma] Strategie (2)"]
        assert sorted(s.scalars(select(GlossaryTerm.canonical))) == ["Anna B.", "Prokura"]
        assert s.scalar(select(GlossaryAlias)) is None and s.scalar(select(GlossarySuggestion)) is None
        stored = all_text(s)
        for name in ("Becker", "becker", "Braun", "Brandt", "Schmidt", "ühlental", "MTB"):
            assert name not in stored, name


def test_req_016_the_cleanup_rewrites_the_lexicon_and_deletes_no_entry(session_factory, old_data):
    with session_factory() as s:
        counts = redaction_admin.cleanup(s, BOTH, apply=True)
    assert counts["knowledge"] == 6  # three entries, two other names (one collides and goes), one excluded title
    with session_factory() as s:
        assert sorted(s.scalars(select(KnowledgeEntry.title))) == \
            ["Kernbankensystem", "[Firma] Datenplattform", "[Firma] Datenplattform (2)"]
        core = s.scalar(select(KnowledgeEntry).where(KnowledgeEntry.title == "Kernbankensystem"))
        assert (core.definition, core.from_conversations, core.from_claude) == \
            ("Bei [Firma] das zentrale System", "Frau B. erklärte es", "Auch [Firma] nutzt eins")
        assert s.scalars(select(KnowledgeAlias.alias)).all() == ["[Firma] Kernbank"]
        assert s.scalars(select(KnowledgeExcluded.title)).all() == ["[Firma] Intern"]


def test_req_017_the_cleanup_rewrites_documents_and_deletes_none(session_factory, old_data):
    with session_factory() as s:
        docs = [Document(title="Mühlental Bank Übergabe", overview="Von Anna Becker"), Document(title="MTB Übergabe")]
        s.add_all(docs)
        s.flush()
        s.add_all([DocumentChapter(document_id=docs[0].id, title="MTB", body="Fragt Anna Becker"),
                   DocumentQuestion(document_id=docs[0].id, text="Was macht MTB?")])
        s.commit()
    with session_factory() as s:
        assert redaction_admin.cleanup(s, BOTH, apply=True)["documents"] == 5  # overview and title apart
    with session_factory() as s:
        assert sorted(s.scalars(select(Document.title))) == ["[Firma] Übergabe", "[Firma] Übergabe (2)"]
        assert s.get(Document, 1).overview == "Von Anna B."
        assert s.execute(select(DocumentChapter.title, DocumentChapter.body)).one() == ("[Firma]", "Fragt Anna B.")
        assert s.scalars(select(DocumentQuestion.text)).one() == "Was macht [Firma]?"


def test_req_015_an_excluded_person_stays_excluded_after_the_cleanup(session_factory, old_data):
    with session_factory() as s:
        redaction_admin.cleanup(s, BOTH, apply=True)
        assert "eve s." in svc.excluded_people(s) and "Eve S." not in svc.known_people(s)


def test_req_012_the_preview_changes_nothing_and_a_second_run_changes_nothing(session_factory, old_data):
    with session_factory() as s:
        before = all_text(s)
        preview = redaction_admin.cleanup(s, BOTH, apply=False)
    with session_factory() as s:
        assert all_text(s) == before and s.scalar(select(ShortName)) is None
        assert redaction_admin.cleanup(s, BOTH, apply=True) == preview
    with session_factory() as s:
        assert set(redaction_admin.cleanup(s, BOTH, apply=True).values()) == {0}


def test_req_012_the_cleanup_page_counts_asks_and_cleans(client, session_factory, old_data):
    admin = client.get("/admin").text
    assert 'href="/admin/redact"' in admin and "Firma und Nachnamen" in admin
    page = client.get("/admin/redact").text
    assert "Firmennamen in der Liste: 4. Nachnamen kürzen: an." in page
    assert "<li>Transkriptstellen: 4</li>" in page and "<li>Personen, die eine Kurzform bekommen: 4</li>" in page
    assert "Jetzt bereinigen" in page
    with session_factory() as s:
        assert s.scalar(select(ShortName)) is None
    assert client.post("/admin/redact", data={"csrf": "wrong"}).status_code == 403
    done = client.post("/admin/redact", data={"csrf": csrf(client)}, follow_redirects=False)
    assert done.status_code == 303 and done.headers["location"] == "/admin/redact?done=1"
    after = client.get("/admin/redact?done=1").text
    assert "Bereinigt." in after and "In den gespeicherten Daten steht nichts mehr" in after and "Jetzt bereinigen" not in after


def test_req_012_without_settings_the_page_says_what_is_missing(session_factory, monkeypatch):
    monkeypatch.delenv("REDACT_TERMS", raising=False)
    monkeypatch.delenv("REDACT_KEY", raising=False)

    def override():
        with session_factory() as session:
            yield session

    webapp.app.dependency_overrides[webapp.get_session] = override
    try:
        page = TestClient(webapp.app, base_url="http://localhost").get("/admin/redact").text
    finally:
        webapp.app.dependency_overrides.clear()
    assert "Weder REDACT_TERMS noch REDACT_KEY ist gesetzt." in page and "Jetzt bereinigen" not in page
