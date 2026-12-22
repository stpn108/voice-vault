"""The documents (REQ-017 criteria 6, 10 to 17): chapters, order, questions, tasks, Markdown, the mind map."""
import datetime as dt

import pytest
from sqlalchemy import select

import documentation_intake as intake
import documentation_service as svc
from database import (Document, DocumentChapter, DocumentChapterSource, DocumentQuestion, Recording, TextVersion, Todo,
                      TodoEvent)
from tests.helpers import add_recording

NOW = dt.datetime(2026, 12, 22, 9, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def doc(db_session):
    """"Übergabe CRM" with the areas Abläufe (sub-chapters Monatsabschluss, Export) and Systeme, two recordings."""
    first, second = (add_recording(db_session, i, started=NOW - dt.timedelta(days=3 - i)) for i in (1, 2))
    doc = intake.make_documentation(db_session, NOW, first.id, title="Übergabe CRM")
    intake.make_documentation(db_session, NOW, second.id, document_id=doc.id)
    area = svc.add_chapter(db_session, NOW, doc.id, title="Abläufe", source_id=first.id)
    for title in ("Monatsabschluss", "Export"):
        svc.add_chapter(db_session, NOW, doc.id, title=title, text=f"Text {title}", parent_id=area.id,
                        source_id=first.id)
    svc.add_chapter(db_session, NOW, doc.id, title="Systeme", text="Das CRM.", source_id=second.id)
    return doc


def ids(session):
    return {c.title: c.id for c in session.scalars(select(DocumentChapter))}


def outline(session, doc):
    return [(r.number, r.chapter.title) for r in svc.get_view(session, doc.id).chapters()]


def test_req_017_chapters_are_numbered_on_two_levels(db_session, doc):
    assert outline(db_session, doc) == [("1", "Abläufe"), ("1.1", "Monatsabschluss"), ("1.2", "Export"),
                                        ("2", "Systeme")]


def test_req_017_an_update_replaces_the_text_keeps_the_old_one_and_adds_the_source(db_session, doc):
    chapter = ids(db_session)["Monatsabschluss"]
    svc.update_chapter(db_session, NOW, doc.id, chapter, text="Neu", source_id=2)
    row = svc.get_view(db_session, doc.id).areas[0].children[0]
    assert row.chapter.body == "Neu" and [r.id for r in row.sources] == [1, 2]
    assert [(v.kind, v.body) for v in db_session.scalars(select(TextVersion))] == [("document", "Text Monatsabschluss")]


@pytest.mark.parametrize("change, message", [
    (lambda s, d, c: svc.add_chapter(s, NOW, d, title="systeme"), "exists already"),
    (lambda s, d, c: svc.add_chapter(s, NOW, d, title="Dritte Ebene", parent_id=c["Export"]), "two levels"),
    (lambda s, d, c: svc.move_chapter(s, NOW, d, c["Abläufe"], parent_id=c["Systeme"]), "two levels"),
    (lambda s, d, c: svc.move_chapter(s, NOW, d, c["Systeme"], parent_id=c["Systeme"]), "two levels"),
    (lambda s, d, c: svc.update_chapter(s, NOW, d, c["Export"], title="monatsabschluss"), "exists already"),
    (lambda s, d, c: svc.add_chapter(s, NOW, d, title=" "), "1 to 120"),
    (lambda s, d, c: svc.add_chapter(s, NOW, d, title="Lang", text="x" * 8001), "8000"),
    (lambda s, d, c: svc.set_overview(s, NOW, d, "x" * 1501), "1500"),
    (lambda s, d, c: svc.update_chapter(s, NOW, d + 1, c["Export"], text="x"), "no chapter"),
])
def test_req_017_the_structure_is_guarded(db_session, doc, change, message):
    before = outline(db_session, doc)
    with pytest.raises(svc.DocumentError, match=message):
        change(db_session, doc.id, ids(db_session))
    assert outline(db_session, doc) == before


def test_req_017_the_same_title_is_fine_in_another_place(db_session, doc):
    svc.add_chapter(db_session, NOW, doc.id, title="Export", parent_id=ids(db_session)["Systeme"])
    assert ("2.1", "Export") in outline(db_session, doc)


@pytest.mark.parametrize("title, step, expected", [
    ("Export", -1, ["Abläufe", "Export", "Monatsabschluss", "Systeme"]),
    ("Abläufe", 1, ["Systeme", "Abläufe", "Monatsabschluss", "Export"]),
    ("Abläufe", -1, ["Abläufe", "Monatsabschluss", "Export", "Systeme"]),
    ("Systeme", 1, ["Abläufe", "Monatsabschluss", "Export", "Systeme"]),
])
def test_req_017_chapters_move_up_and_down(db_session, doc, title, step, expected):
    svc.step_chapter(db_session, NOW, doc.id, ids(db_session)[title], step)
    assert [t for _, t in outline(db_session, doc)] == expected


def test_req_017_a_sub_chapter_moves_into_another_area(db_session, doc):
    c = ids(db_session)
    svc.move_chapter(db_session, NOW, doc.id, c["Export"], parent_id=c["Systeme"])
    assert outline(db_session, doc)[-1] == ("2.1", "Export")


# --- criterion 13: open questions -------------------------------------------------------------------
def test_req_017_questions_open_close_and_stay_deleted(db_session, doc):
    text = "Wer vertritt beim Monatsabschluss?"
    q = svc.add_question(db_session, NOW, doc.id, text, chapter_id=ids(db_session)["Monatsabschluss"], by="claude")
    with pytest.raises(svc.DocumentError, match="already"):
        svc.add_question(db_session, NOW, doc.id, "wer vertritt beim  Monatsabschluss", by="claude")
    svc.set_question_status(db_session, NOW, doc.id, q.id, "closed")
    assert svc.get_view(db_session, doc.id).open_questions() == []
    svc.set_question_status(db_session, NOW, doc.id, q.id, "deleted")
    with pytest.raises(svc.DocumentError, match="deleted by the owner"):
        svc.add_question(db_session, NOW, doc.id, text, by="claude")
    assert svc.get_view(db_session, doc.id).questions == []
    assert f"question_id {q.id} (deleted by the owner, do not ask it again" in svc.model_text(db_session, doc.id)
    assert db_session.scalars(select(Todo)).all() == []


# --- criterion 16: the owner ------------------------------------------------------------------------
def test_req_017_the_model_sees_what_the_owner_edited_last(db_session, doc):
    svc.update_chapter(db_session, NOW, doc.id, ids(db_session)["Export"], text="Von mir")
    assert svc.model_text(db_session, doc.id).count("edited last by the owner") == 1
    svc.update_chapter(db_session, NOW, doc.id, ids(db_session)["Export"], text="Von Claude", source_id=2)
    assert "edited last by the owner" not in svc.model_text(db_session, doc.id)


def test_req_017_two_documents_cannot_share_a_title(db_session, doc):
    other = intake.make_documentation(db_session, NOW, add_recording(db_session, 9).id, title="Übergabe ERP")
    with pytest.raises(svc.TitleTaken):
        svc.rename(db_session, NOW, other.id, "ÜBERGABE crm")
    svc.rename(db_session, NOW, doc.id, "übergabe CRM")  # its own title in another spelling
    assert doc.title == "übergabe CRM"


def test_req_017_deleting_an_area_takes_its_sub_chapters_and_keeps_questions(db_session, doc):
    c = ids(db_session)
    q = svc.add_question(db_session, NOW, doc.id, "Wohin geht der Export?", chapter_id=c["Export"], by="claude")
    svc.delete_chapter(db_session, NOW, doc.id, c["Abläufe"])
    assert outline(db_session, doc) == [("1", "Systeme")]
    assert db_session.get(DocumentQuestion, q.id).chapter_id is None
    assert len(db_session.scalars(select(DocumentChapterSource)).all()) == 1


def test_req_017_deleting_a_document_keeps_its_recordings_marked_until_assigned_anew(db_session, doc):
    db_session.get(Recording, 1).documented_at = NOW
    svc.add_question(db_session, NOW, doc.id, "Frage?", by="owner")
    svc.delete_document(db_session, doc.id)
    for model in (Document, DocumentChapter, DocumentChapterSource, DocumentQuestion):
        assert db_session.scalars(select(model)).all() == []
    rec = db_session.get(Recording, 1)
    assert (rec.purpose, rec.document_id) == ("documentation", None)
    intake.make_documentation(db_session, NOW, 1, title="Neu")
    assert rec.document_id is not None and rec.documented_at is None


# --- criterion 6: tasks of the recording ------------------------------------------------------------
def test_req_017_only_ticked_unfinished_tasks_of_the_recording_are_dropped(db_session, doc):
    def task(title, **values):
        row = Todo(title=title, **{"created_by": "claude", "recording_id": 1, "status": "open", **values})
        db_session.add(row)
        db_session.commit()
        return row
    a, b = task("Export prüfen"), task("Termin", status="in_progress")
    done, mine, other = task("Fertig", status="done"), task("Meine", created_by="owner"), task("Andere", recording_id=2)
    assert {t.id for t in svc.tasks_from(db_session, 1)} == {a.id, b.id}
    assert svc.drop_tasks(db_session, NOW, 1, [a.id, done.id, mine.id, other.id], "wurde Doku") == 1
    assert [t.status for t in (a, b, done, mine, other)] == ["dropped", "in_progress", "done", "open", "open"]
    [event] = db_session.scalars(select(TodoEvent)).all()
    assert (event.kind, event.actor, event.note) == ("dropped", "owner", "wurde Doku")


# --- criteria 15 and 17: mind map and Markdown ------------------------------------------------------
def test_req_017_the_mind_map_follows_the_chapters(db_session, doc):
    data = svc.map_data(svc.get_view(db_session, doc.id))
    assert data["label"] == "Übergabe CRM"
    assert [(a["label"], [s["label"] for s in a["children"]]) for a in data["children"]] == [
        ("Abläufe", ["Monatsabschluss", "Export"]), ("Systeme", [])]
    assert data["children"][1]["anchor"] == f"chapter-{ids(db_session)['Systeme']}"


@pytest.mark.parametrize("heading, closing", [("", ""), ("Offene Fragen", "Namen sind ersetzt.")])
def test_req_017_markdown_holds_the_document_and_only_on_request_the_questions(db_session, doc, heading, closing):
    svc.set_overview(db_session, NOW, doc.id, "[Firma] nutzt das CRM.")
    svc.add_question(db_session, NOW, doc.id, "Wer vertritt?", by="claude")
    text = svc.markdown(svc.get_view(db_session, doc.id), heading, closing)
    assert text.startswith("# Übergabe CRM\n\n[Firma] nutzt das CRM.\n\n## 1 Abläufe\n\n### 1.1 Monatsabschluss\n\nText")
    assert ("- Wer vertritt?" in text) is bool(heading)
    assert text.endswith("---\n\nNamen sind ersetzt.\n") is bool(closing)
