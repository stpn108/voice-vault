"""The lexicon pages (REQ-016 criteria 12 to 15, 17): list, search, entry, owner edits, merge, delete, catch-up."""
import dataclasses
import datetime as dt

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import knowledge_service
import webapp
from config import load_config
from database import KnowledgeEntry, KnowledgeExcluded
from tests.helpers import add_recording

NOW = dt.datetime.now(dt.timezone.utc)
RAG_DEF = "Ein Sprachmodell beantwortet Fragen mithilfe einer Suche in eigenen Dokumenten."


@pytest.fixture
def client(session_factory):
    def override():
        with session_factory() as session:
            yield session

    webapp.app.dependency_overrides[webapp.get_session] = override
    yield TestClient(webapp.app, base_url="http://localhost")
    webapp.app.dependency_overrides.clear()


@pytest.fixture
def entries(session_factory):
    """RAG (from a kept and a discarded recording) and Feature Store; returns their ids and the recording ids."""
    with session_factory() as s:
        kept = add_recording(s, 1, started=NOW - dt.timedelta(days=2), title="Architektur-Runde")
        gone = add_recording(s, 2, started=NOW - dt.timedelta(days=1))
        rag = knowledge_service.add_entry(s, NOW, title="Retrieval Augmented Generation", aliases=["RAG"],
                                          recording_id=kept.id, definition=RAG_DEF,
                                          from_conversations="Die Suche war zu ungenau.",
                                          from_claude="RAG verbindet ein Sprachmodell mit einer **Suche**.")
        knowledge_service.update_entry(s, NOW, name="RAG", recording_id=gone.id, from_conversations="Neu.")
        gone.discarded_at = NOW
        store = knowledge_service.add_entry(s, NOW, title="Feature Store", recording_id=kept.id,
                                            definition="Ein Speicher für Merkmale.")
        s.commit()
        return {"rag": rag.id, "store": store.id, "kept": kept.id, "gone": gone.id}


def post(client, path, **data):
    return client.post(path, data={"csrf": webapp.csrf_token(), **data}, follow_redirects=False)


# --- criterion 12: the page "Lexikon" -------------------------------------------------------------
def test_req_016_top_bar_links_the_lexicon(client):
    assert 'href="/knowledge">Lexikon</a>' in client.get("/recordings").text


@pytest.mark.parametrize("path", ["/knowledge", "/knowledge/1"])
def test_req_016_top_bar_marks_the_lexicon_on_its_pages(client, entries, path):
    html = client.get(path).text
    assert '<a class="nav current" href="/knowledge">Lexikon</a>' in html
    assert '<a class="nav current" href="/recordings">' not in html


def test_req_016_list_is_a_to_z_with_names_and_definition(client, entries):
    html = client.get("/knowledge").text
    assert html.index("Feature Store") < html.index("Retrieval Augmented Generation")
    assert "Auch: RAG" in html and RAG_DEF in html and "2 Gespräch(e)" in html


@pytest.mark.parametrize("query, shown, hidden", [
    ("rag", "Retrieval Augmented Generation", "Feature Store"),
    ("MERKMALE", "Feature Store", "Retrieval Augmented Generation"),
    ("ungenau", None, None),
])
def test_req_016_search_covers_names_and_texts_any_case(client, entries, query, shown, hidden):
    html = client.get("/knowledge", params={"q": query}).text
    if shown:
        assert f'/knowledge/{entries["rag" if "Retrieval" in shown else "store"]}"' in html
        assert f'/knowledge/{entries["store" if "Retrieval" in shown else "rag"]}"' not in html
    else:
        assert "Kein Eintrag passt" in html


def test_req_016_entry_page_sets_claudes_text_apart_and_lists_sources(client, entries):
    html = client.get(f"/knowledge/{entries['rag']}").text
    assert "Aus den Gesprächen" in html and "Neu." in html
    claude = html[html.index('data-section="claude"'):]
    assert "Ergänzt von Claude, nicht aus den Gesprächen" in html and "<strong>Suche</strong>" in claude
    assert f'href="/recordings/{entries["kept"]}"' in html and "Architektur-Runde" in html
    assert f'href="/recordings/{entries["gone"]}"' not in html and "verworfene Aufnahme" in html
    assert "von Claude" in html


def test_req_016_entry_text_is_escaped(client, session_factory):
    with session_factory() as s:
        rec = add_recording(s, 1)
        entry = knowledge_service.add_entry(s, NOW, title="XSS", recording_id=rec.id, definition="<script>x</script>",
                                            from_claude="<img src=x onerror=alert(1)>")
        entry_id = entry.id
    html = client.get(f"/knowledge/{entry_id}").text
    assert "<script>x</script>" not in html and "<img src=x" not in html


def test_req_016_unknown_entry_is_404(client):
    assert client.get("/knowledge/999").status_code == 404


# --- criterion 13: the owner corrects -------------------------------------------------------------
def test_req_016_owner_field_saves_and_marks_the_owner(client, entries, session_factory):
    response = post(client, f"/knowledge/{entries['rag']}/field", field="from_claude", value="Meine Fassung.")
    assert response.json() == {"ok": True}
    with session_factory() as s:
        entry = s.get(KnowledgeEntry, entries["rag"])
        assert (entry.from_claude, entry.updated_by) == ("Meine Fassung.", "owner")
    assert "von Dir" in client.get(f"/knowledge/{entries['rag']}").text


def test_req_016_owner_name_taken_is_refused_with_a_notice(client, entries):
    response = post(client, f"/knowledge/{entries['store']}/field", field="aliases", value="Merkmalspeicher\nRAG")
    assert response.status_code == 400
    assert response.json()["error"] == "Nicht gespeichert: Diesen Namen hat schon „Retrieval Augmented Generation“."


def test_req_016_owner_text_is_redacted(client, entries, session_factory):
    webapp.app.dependency_overrides[webapp.get_config] = lambda: dataclasses.replace(
        load_config(), redact_terms=("Acme GmbH",))
    post(client, f"/knowledge/{entries['rag']}/field", field="from_conversations", value="Bei Acme GmbH zu langsam.")
    with session_factory() as s:
        assert s.get(KnowledgeEntry, entries["rag"]).from_conversations == "Bei [Firma] zu langsam."


@pytest.mark.parametrize("path", ["/field", "/merge", "/delete"])
def test_req_016_changes_need_the_csrf_token(client, entries, path):
    response = client.post(f"/knowledge/{entries['rag']}{path}",
                           data={"field": "title", "value": "x", "target_id": entries["store"]})
    assert response.status_code == 403


# --- criterion 14: merge --------------------------------------------------------------------------
def test_req_016_merge_goes_to_the_target_and_removes_the_source(client, entries, session_factory):
    response = post(client, f"/knowledge/{entries['store']}/merge", target_id=entries["rag"])
    assert response.status_code == 303 and response.headers["location"] == f"/knowledge/{entries['rag']}"
    with session_factory() as s:
        assert s.get(KnowledgeEntry, entries["store"]) is None
    assert "Feature Store" in client.get(f"/knowledge/{entries['rag']}").text


# --- criterion 15: delete and exclude -------------------------------------------------------------
def test_req_016_delete_with_exclude_lists_the_title_and_release_allows_it_again(client, entries, session_factory):
    response = post(client, f"/knowledge/{entries['store']}/delete", exclude="1")
    assert response.headers["location"] == "/knowledge?done=deleted"
    html = client.get(response.headers["location"]).text
    assert "Ausgeschlossene Begriffe" in html and "Feature Store" in html and "Eintrag gelöscht." in html
    with session_factory() as s:
        excluded_id = s.scalar(select(KnowledgeExcluded.id))
    assert post(client, f"/knowledge/excluded/{excluded_id}/release").headers["location"] == "/knowledge?done=released"
    with session_factory() as s:
        assert s.scalar(select(KnowledgeExcluded)) is None


def test_req_016_delete_without_exclude_excludes_nothing(client, entries, session_factory):
    post(client, f"/knowledge/{entries['store']}/delete")
    with session_factory() as s:
        assert s.scalar(select(KnowledgeExcluded)) is None and s.get(KnowledgeEntry, entries["store"]) is None


# --- criterion 17: the catch-up page --------------------------------------------------------------
def test_req_016_admin_has_the_catchup_tile(client):
    html = client.get("/admin").text
    assert 'href="/admin/knowledge"' in html and "Lexikon nachholen" in html


def test_req_016_catchup_page_counts_and_starts_nothing(client, session_factory):
    with session_factory() as s:
        for i in range(3):
            add_recording(s, i, started=NOW - dt.timedelta(days=30 + i), duration_ms=1_800_000)
        add_recording(s, 9, started=NOW - dt.timedelta(days=1))
    html = client.get("/admin/knowledge").text
    assert "3 ältere Aufnahme(n) mit 1,5 Stunden Gespräch sind noch nicht im Lexikon." in html
    assert 'value="start"' in html
    with session_factory() as s:
        assert not knowledge_service.catchup_running(s)


def test_req_016_catchup_starts_and_stops(client, session_factory):
    with session_factory() as s:
        add_recording(s, 1, started=NOW - dt.timedelta(days=30))
    assert post(client, "/admin/knowledge", action="start").headers["location"] == "/admin/knowledge"
    html = client.get("/admin/knowledge").text
    assert "Das Nachholen läuft." in html and 'value="stop"' in html
    post(client, "/admin/knowledge", action="stop")
    with session_factory() as s:
        assert not knowledge_service.catchup_running(s)


def test_req_016_catchup_says_when_nothing_is_left(client):
    html = client.get("/admin/knowledge").text
    assert "Alle älteren Aufnahmen sind im Lexikon." in html and 'value="start"' not in html


def test_req_016_catchup_refuses_an_unknown_action(client):
    assert post(client, "/admin/knowledge", action="go").status_code == 400
