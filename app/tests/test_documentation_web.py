"""The documentation pages (REQ-017 criteria 2, 3, 6, 13 to 17): notice, choice, document, edits, copy, print."""
import dataclasses
import datetime as dt
import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import documentation_intake as intake
import documentation_service as svc
import webapp
from config import load_config
from database import Document, DocumentChapter, DocumentQuestion, Recording, TextVersion, Todo
from tests.helpers import add_recording

NOW = dt.datetime.now(dt.timezone.utc)
CLOSING = "Firmenname und Nachnamen sind in diesem Dokument bewusst ersetzt oder gekürzt."


@pytest.fixture
def client(session_factory):
    def override():
        with session_factory() as session:
            yield session

    webapp.app.dependency_overrides[webapp.get_session] = override
    yield TestClient(webapp.app, base_url="http://localhost")
    webapp.app.dependency_overrides.clear()


def use_config(**values):
    webapp.app.dependency_overrides[webapp.get_config] = lambda: dataclasses.replace(load_config(), **values)


@pytest.fixture
def solo(session_factory):
    """A solo recording that waits."""
    with session_factory() as s:
        return add_recording(s, 1, title="Notiz", purpose="ask", decide_by=NOW + dt.timedelta(hours=5)).id


@pytest.fixture
def doc(session_factory):
    """A document (id 1) with the area Abläufe (1), its sub-chapter Export (2), Systeme (3) and a question (1)."""
    with session_factory() as s:
        kept = add_recording(s, 11, title="Übergabe Teil 1").id
        gone = add_recording(s, 12)
        waiting = add_recording(s, 13, title="Übergabe Teil 3").id
        for rec_id in (kept, gone.id, waiting):
            intake.make_documentation(s, NOW, rec_id, title="Übergabe CRM")
        svc.add_chapter(s, NOW, 1, title="Abläufe", source_id=kept)
        svc.add_chapter(s, NOW, 1, title="Export", text="1. **Starten**\n2. Prüfen", parent_id=1, source_id=gone.id)
        svc.add_chapter(s, NOW, 1, title="Systeme", text="[Firma] nutzt das CRM.", source_id=kept)
        svc.set_overview(s, NOW, 1, "Alles zum CRM.")
        svc.add_question(s, NOW, 1, "Wer vertritt?", chapter_id=2, by="claude")
        s.get(Recording, kept).documented_at = NOW
        gone.documented_at = gone.discarded_at = NOW
        s.commit()
        return {"kept": kept, "gone": gone.id, "waiting": waiting}


def post(client, path, **data):
    return client.post(path, data={"csrf": webapp.csrf_token(), **data}, follow_redirects=False)


def row(session_factory, model, row_id=1):
    with session_factory() as s:
        return s.get(model, row_id)


# --- criteria 2 and 3: the decision -----------------------------------------------------------------
def test_req_017_every_page_asks_about_waiting_recordings(client, solo):
    for path in ("/recordings", "/todos", "/documents", "/admin"):
        html = client.get(path).text
        assert "1 Aufnahme nur mit Dir: Dokumentation oder normal auswerten?" in html and "/documents/waiting" in html


def test_req_017_without_waiting_recordings_there_is_no_notice(client, doc):
    assert "data-solo-notice" not in client.get("/recordings").text


def test_req_017_the_list_shows_title_time_left_and_both_ways(client, solo):
    html = client.get("/documents/waiting").text
    assert "Notiz" in html and "noch etwa 5 Std." in html
    assert f'action="/recordings/{solo}/documentation"' in html and f'action="/recordings/{solo}/conversation"' in html


def test_req_017_a_new_title_creates_the_document(client, session_factory, solo):
    reply = post(client, f"/recordings/{solo}/documentation", title="Übergabe CRM")
    assert (reply.status_code, reply.headers["location"]) == (303, "/documents/1")
    assert row(session_factory, Recording, solo).document_id == 1


def test_req_017_normal_analysis_releases_the_recording(client, session_factory, solo):
    assert post(client, f"/recordings/{solo}/conversation").status_code == 303
    rec = row(session_factory, Recording, solo)
    assert (rec.purpose, rec.decided_by) == ("", "owner")
    assert post(client, f"/recordings/{solo}/conversation").status_code == 400


# --- criterion 6: later, with tasks -----------------------------------------------------------------
def test_req_017_an_analysed_recording_lists_its_tasks_none_ticked(client, session_factory):
    with session_factory() as s:
        rec = add_recording(s, 1, analyzed_at=NOW).id
        s.add_all([Todo(title=t, recording_id=rec, created_by="claude") for t in ("Export prüfen", "Termin finden")])
        s.commit()
    assert "Als Dokumentation verwenden" in client.get(f"/recordings/{rec}").text
    reply = post(client, f"/recordings/{rec}/documentation", title="Übergabe")
    assert reply.headers["location"] == f"/recordings/{rec}/tasks"
    html = client.get(reply.headers["location"]).text
    assert html.count('name="todo_id"') == 2 and " checked" not in html
    assert post(client, f"/recordings/{rec}/tasks", todo_id=["1"]).headers["location"] == "/documents/1"
    assert [row(session_factory, Todo, i).status for i in (1, 2)] == ["dropped", "open"]


def test_req_017_a_recording_page_names_its_document(client, doc):
    html = client.get(f"/recordings/{doc['waiting']}").text
    assert '<a href="/documents/1">Übergabe CRM</a>' in html and "Wird noch eingearbeitet." in html


# --- criteria 14 and 15: the pages ------------------------------------------------------------------
def test_req_017_the_list_of_documents(client, doc):
    html = client.get("/documents").text
    assert "Übergabe CRM" in html and "3 Kapitel · 1 offene Fragen" in html
    assert '<a class="nav current" href="/documents">Dokus</a>' in html


def test_req_017_the_document_page_shows_everything(client, doc):
    html = client.get("/documents/1").text
    for part in ("Alles zum CRM.", "1.1 Export", 'id="chapter-2"', 'href="#chapter-3"', "<strong>Starten</strong>",
                 "Wer vertritt?", "verworfene Aufnahme", f'href="/recordings/{doc["kept"]}"',
                 "1 Aufnahme(n) werden noch eingearbeitet"):
        assert part in html, part
    assert f'href="/recordings/{doc["gone"]}"' not in html


def payload(client):
    html = client.get("/documents/1").text
    return json.loads(re.search(r'id="document-data">(.*?)</script>', html, re.DOTALL).group(1))


def test_req_017_the_page_carries_the_mind_map(client, doc):
    data = payload(client)["map"]
    assert data["label"] == "Übergabe CRM" and [a["label"] for a in data["children"]] == ["Abläufe", "Systeme"]
    assert data["children"][0]["children"][0]["anchor"] == "chapter-2"


@pytest.mark.parametrize("path", ["/documents/99", "/documents/99/print", "/recordings/99/tasks"])
def test_req_017_unknown_ids_are_not_found(client, path):
    assert client.get(path).status_code == 404


def test_req_017_recorded_text_cannot_become_markup(client, session_factory, doc):
    with session_factory() as s:
        svc.update_chapter(s, NOW, 1, 3, title="</script><img src=x>", text="<script>alert(1)</script>")
    for path in ("/documents/1", "/documents/1/print"):
        html = client.get(path).text
        assert "<script>alert" not in html and "<img src=x>" not in html


# --- criterion 16: the owner corrects ---------------------------------------------------------------
@pytest.mark.parametrize("path, field, value, model, row_id, column", [
    ("/documents/1/field", "title", "Übergabe ERP", Document, 1, "title"),
    ("/documents/1/field", "overview", "Neu", Document, 1, "overview"),
    ("/documents/1/chapters/2/field", "title", "Datenexport", DocumentChapter, 2, "title"),
    ("/documents/1/chapters/2/field", "text", "Neu", DocumentChapter, 2, "body"),
])
def test_req_017_a_field_saves_and_keeps_the_old_text(client, session_factory, doc, path, field, value, model, row_id,
                                                      column):
    old = getattr(row(session_factory, model, row_id), column)
    assert post(client, path, field=field, value=value).json() == {"ok": True}
    assert getattr(row(session_factory, model, row_id), column) == value
    with session_factory() as s:
        assert [v.body for v in s.scalars(select(TextVersion))] == [old]


@pytest.mark.parametrize("path, field, value, message", [
    ("/documents/1/chapters/3/field", "title", "abläufe", "gibt es hier schon"),
    ("/documents/1/chapters/3/field", "title", "", "Nicht gespeichert"),
    ("/documents/1/field", "overview", "x" * 1501, "Nicht gespeichert"),
])
def test_req_017_a_refused_edit_says_why(client, doc, path, field, value, message):
    reply = post(client, path, field=field, value=value)
    assert reply.status_code == 400 and message in reply.json()["error"]


def test_req_017_the_owners_text_is_redacted(client, session_factory, doc):
    use_config(redact_terms=("Acme GmbH",))
    post(client, "/documents/1/chapters/2/field", field="text", value="Bei Acme GmbH")
    post(client, "/documents/1/questions", text="Wen fragt Acme GmbH?")
    assert row(session_factory, DocumentChapter, 2).body == "Bei [Firma]"
    assert row(session_factory, DocumentQuestion, 2).text == "Wen fragt [Firma]?"


def test_req_017_chapters_are_added_moved_and_deleted(client, session_factory, doc):
    def order():
        with session_factory() as s:
            return [r.chapter.title for r in svc.get_view(s, 1).chapters()]
    post(client, "/documents/1/chapters", title="Kontakte", parent_id="1")
    assert order() == ["Abläufe", "Export", "Kontakte", "Systeme"]
    post(client, "/documents/1/chapters/4/move", to="up")
    assert order() == ["Abläufe", "Kontakte", "Export", "Systeme"]
    post(client, "/documents/1/chapters/4/move", to="3")
    assert order() == ["Abläufe", "Export", "Systeme", "Kontakte"]
    post(client, "/documents/1/chapters/1/delete")
    assert order() == ["Systeme", "Kontakte"]


def test_req_017_questions_are_closed_and_deleted_by_the_owner(client, session_factory, doc):
    post(client, "/documents/1/questions/1", status="closed")
    assert "Erledigte Fragen" in client.get("/documents/1").text
    post(client, "/documents/1/questions/1", status="deleted")
    assert "Wer vertritt?" not in client.get("/documents/1").text


def test_req_017_deleting_asks_first_and_keeps_the_recordings(client, session_factory, doc):
    html = client.get("/documents/1").text
    assert re.search(r'action="/documents/1/delete" data-confirm="[^"]+"', html)
    assert re.search(r'action="/documents/1/chapters/1/delete" data-confirm="[^"]+"', html)
    assert post(client, "/documents/1/delete").headers["location"] == "/documents"
    rec = row(session_factory, Recording, doc["waiting"])
    assert (rec.purpose, rec.document_id) == ("documentation", None)
    assert "gehört aber zu keiner mehr" in client.get(f"/recordings/{doc['waiting']}").text


@pytest.mark.parametrize("path", [
    "/recordings/1/documentation", "/recordings/1/conversation", "/recordings/1/tasks", "/documents/1/field",
    "/documents/1/chapters", "/documents/1/chapters/1/field", "/documents/1/chapters/1/move",
    "/documents/1/chapters/1/delete", "/documents/1/questions", "/documents/1/questions/1", "/documents/1/delete",
])
def test_req_017_every_change_needs_the_token(client, doc, path):
    data = {"csrf": "wrong", "field": "title", "title": "x", "to": "up", "text": "x", "status": "closed"}
    assert client.post(path, data=data, follow_redirects=False).status_code == 403


# --- criterion 17: handing over ---------------------------------------------------------------------
@pytest.mark.parametrize("config, closing", [
    ({"redact_terms": ("Acme",), "redact_key": ""}, True), ({"redact_terms": (), "redact_key": "k" * 32}, True),
    ({"redact_terms": (), "redact_key": ""}, False),
])
def test_req_017_copy_and_print_keep_the_placeholder_and_say_so(client, doc, config, closing):
    use_config(**config)
    data, page = payload(client), client.get("/documents/1/print").text
    for text in (data["plain"], data["questions"], page):
        assert "[Firma] nutzt das CRM." in text and (CLOSING in text) is closing
    assert "Wer vertritt?" in data["questions"] and "Wer vertritt?" not in data["plain"] + page
    assert "Wer vertritt?" in client.get("/documents/1/print?questions=1").text


def test_req_017_the_print_view_has_no_navigation(client, doc):
    html = client.get("/documents/1/print").text
    assert "/recordings" not in html and "1.1 Export" in html
