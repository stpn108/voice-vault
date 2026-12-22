# REQ-017: Documentation from recordings in which only the owner speaks, with chapters, open questions and a mind map

| | |
|---|---|
| **Status** | IMPLEMENTED (approved by the owner in chat, 2026-12-22, developer mode) |
| **Date** | 2026-12-22 |
| **Requested by** | Dennis Winter |
| **Implemented in** | — |
| **Related decisions** | D-023, D-024, D-032, D-046, D-062, D-072, D-079, D-082, D-088, D-089, D-090, D-091 |
| **Supersedes / superseded by** | — |

## Owner ask (verbatim)

> wenn ich den Voice Vault auch nutzen möchte, um quasi eine Dokumentation zu erstellen, also wo nur ich spreche und auf
> Basis von dem, was ich erzählt bekomme, eine Dokumentation erstellt wird. Es geht konkret zum Beispiel um eine
> Übergabe. Ne? Wie könnte man das denn machen? Wird im Moment gerade eine Aufnahme mit nur einem Sprecher, der dann ich
> bin, ausgewertet? Wenn nein, müssten wir das machen. Und dann müssten wir auch noch eben irgendwie überlegen, wie
> können wir denn letztendlich dann dafür sorgen, dass wenn es nur ein Sprecher ist oder wenn es ich bin, dass ich
> irgendwie triggern kann, dass es eine Dokumentation ist und dass es in ein großes, ja, dass man halt eben irgendwie
> die Dokumentation irgendwie strukturiert, vielleicht eben irgendwie auch noch mit einem entsprechenden Mindmap oder
> so, einem eigenen Mindmap und einer Struktur mit unterschiedlichen Themengebieten und so weiter, dass man das eben
> irgendwie da noch reinbringt. Kannst du da mal gucken, was da eine gute Lösung wäre?

> Passt generell, was mich allerdings stutzig macht, ist, es laufen ja, also der Voice Vault pollt ja. Und wenn ich
> nicht schnell genug bin, eine Aufnahme mit #doku zu benennen, dann wertet er das einfach aus. Wie gehen wir denn damit
> um?

> Ja, schreib REQ-017 so als Entwurf

(The third message takes Claude's proposals from the chat of 2026-12-22, including the wait of 24 hours.)

**Scope.** `.claude/project.md` names the REQ-006 routine and the lexicon run as the only analyses. This requirement adds
a third one. With the approval that non-goal names the documentation run too; everything else in it stays.

## Goal

The owner speaks a documentation, for example a handover, in one or several recordings. The app turns them into one
structured document: subject areas with sub-chapters, a list of questions still open, and a mind map of its own. He
decides which recordings are documentation, and no recording of his alone is analysed as a conversation before he had
the chance to say so. He corrects the document and gives it to someone who has no access to voice-vault.

Terms: a "Dokumentation" is one document; a "Solo-Aufnahme" is a recording whose transcript has exactly one speaker
label, whatever the label is.

## Acceptance criteria

The examples use invented content.

### Which recordings are documentation

1. **A solo recording waits for the owner's decision.**
   Given an imported solo recording without `#doku` in its title, when the analysis (REQ-007) picks recordings, then it
   leaves this one out until the owner has decided or 24 hours have passed since its import. The import, its
   verification and the deletion at Plaud do not wait. Recordings with several speakers are picked as before.
   Example: recording 61 has only the speaker "Dennis W.", imported at 10:00 → not analysed at 10:20.

2. **The app asks.**
   Given solo recordings waiting for a decision, then every page shows how many there are, with a link to a list of them
   (title, date, length, time left). Each can be sent to "Dokumentation" or "Normal auswerten" (POST, CSRF).
   "Dokumentation" asks for an existing document or the title of a new one.
   Example: "1 Aufnahme nur mit Dir: Dokumentation oder normal auswerten?"

3. **Without an answer it is analysed normally.**
   Given a waiting solo recording, when `SOLO_DECISION_HOURS` (default 24) have passed since its import, or the owner
   chose "Normal auswerten", then the next analysis run picks it like any other recording. `ANALYSIS_LOOKBACK_DAYS`
   counts from that moment for it, so that waiting never makes it too old for the analysis.
   Example: started 6.5 days ago, imported today, no answer → analysed tomorrow although it is then 7.5 days old.

4. **`#doku` in the title decides at once.**
   Given a title that starts with `#doku` (any case, leading spaces allowed), when the recording is imported, then it is
   documentation, also with several speakers, and the text after `#doku` is the title of the document. Titles match
   without regard to case and runs of spaces; an unknown title creates a new document. A title of only `#doku` waits as
   in criterion 1, without the 24-hour limit, until the owner picks the document. A solo recording, with
   or without `#doku`, is imported without waiting for a speaker name (D-023).
   Example: `#doku Übergabe CRM` and later `#Doku übergabe crm` → both in the document "Übergabe CRM".

5. **A rename at Plaud still counts while the recording waits.**
   Given a waiting solo recording that is still at Plaud, when an import cycle sees that its title now starts with
   `#doku`, then criterion 4 applies. Once it is deleted at Plaud, the decision is made in the app.

6. **Any recording can become documentation later.**
   Given a stored, not discarded recording, whatever its number of speakers and whether analysed or not, when the owner
   presses "Als Dokumentation verwenden" on its page and picks a document, then it joins that document. If the analysis
   has created tasks from it that are still open or in progress, the page lists them and the owner can drop the ticked
   ones in one step; none is ticked for him, and each drop is in the task's log. Topic notes, profiles and lexicon
   entries stay.
   Example: 3 tasks came from recording 58 → listed, 2 ticked → 2 have status dropped, 1 stays open.

7. **Documentation stays out of the other runs.**
   Given a recording marked as documentation, then neither the analysis nor the lexicon run, including its catch-up
   (REQ-016 criterion 17), picks it from then on.

### The run

8. **A run of its own, bounded and traced.**
   Given `ANTHROPIC_API_KEY` is set and `DOCUMENTATION_ENABLED` is not false, then a scheduler job runs every
   `IMPORT_INTERVAL_MINUTES`, one run at a time. A run handles one recording marked as documentation that is not yet
   worked in, oldest first, once its content is stable. It uses `ANALYSIS_MODEL` and `ANALYSIS_EFFORT`, sends at most
   `DOCUMENTATION_MAX_REQUESTS` (default 40) requests, and writes `analysis_runs` and `llm_traces` with kind
   `documentation`. With nothing to do there is no API call. Failures are handled as in REQ-007 criterion 8, with the
   mail subject "voice-vault: documentation failed". Off, it logs one line, and criteria 1 to 3 do not hold recordings.

9. **Own instructions, own tools.**
   Given a run, then the model can read the recording, the glossary and the document, add and rewrite chapters, move
   them, add and close open questions, and mark the recording as worked in. It has no tool that deletes, and no tool of
   the other runs. It can write only to the document of the recording it handles. Tool results are wrapped in ⟦ ⟧.

10. **New content goes to the chapter it belongs to.**
    Given a document with chapters, when another recording joins it, then the model reads the whole document first,
    rewrites the chapters the recording adds to or corrects, and adds a chapter only where none fits. A rewritten text
    replaces the old one as a whole; the old one is kept in `text_versions`. Later statements win over earlier ones.
    Each chapter lists the recordings it came from.
    Example: recording 62 adds a step to "Monatsabschluss" → that chapter has the step, sources 61 and 62, no second
    chapter "Monatsabschluss" exists.

11. **Structure.**
    A document has a title, a short overview (at most 1500 characters) and chapters on at most two levels: subject areas
    and their sub-chapters, each with a title (at most 120 characters), an order and a text in Markdown (at most 8000
    characters). The model derives the subject areas from what was said; for a handover it considers overview, processes,
    systems, contacts, dates and risks, and creates none that would be empty. Two chapters with the same parent cannot
    have the same title.

12. **Only what was said.**
    The instructions say: write what the owner said, in German and in the order a reader needs, not in the order of
    speaking; add no knowledge of your own; where something is missing, unclear or contradictory, add an open question
    instead of filling the gap.

13. **Open questions.**
    Given gaps, then the document lists questions, each optionally tied to a chapter. When a later recording answers one,
    the model closes it; the owner can close, add and delete them. An open question is not a task. A question the owner
    deleted is not asked again: the model sees the deleted ones.
    Example: "Wer vertritt beim Monatsabschluss?" → recording 63 names the deputy → closed, the answer is in the chapter.

### Reading, correcting, handing over

14. **The pages.**
    Given documents, when the owner opens `/documents` (link "Dokus" in the top bar), then he sees title, last change,
    number of chapters and open questions. A document's page shows overview, table of contents, chapters, open questions
    and its recordings, each linked, a discarded one as "verworfene Aufnahme", and says if a recording is still waiting to
    be worked in.

15. **The mind map comes from the chapters.**
    Given a document with chapters, then its page shows a mind map with the document in the middle, the subject areas
    around it and their sub-chapters outside, without a further request to the model. A click on a box goes to the
    chapter. It has zoom and full screen as the task Mindmap.

16. **The owner corrects.**
    When he changes a title, the overview or a chapter and leaves the field, it is saved (as D-032) with the old text in
    `text_versions`. He can add, move and delete chapters and rename or delete a document (POST, CSRF, confirmation for
    deleting). A later run may rewrite his text, but the instructions say to keep his corrections unless a newer
    recording contradicts them; the model sees which chapters he edited last.
    Deleting a document keeps its recordings; they stay marked as documentation without a document and are not worked in
    again until he assigns them anew.

17. **Handing over.**
    Given a document, then "Kopieren" puts it into the clipboard as Markdown and "Drucken" opens a print view without
    navigation, from which the browser makes a PDF. Both hold title, overview and chapters; the open questions only if
    the owner ticks them. Both keep "[Firma]" and the shortened surnames exactly as stored, and end with one line that
    says so: "Firmenname und Nachnamen sind in diesem Dokument bewusst ersetzt oder gekürzt." The line is left out when
    neither `REDACT_TERMS` nor `REDACT_KEY` is set.
    Example: "[Firma] nutzt das CRM" → the copy says "[Firma] nutzt das CRM".

18. **The rules for stored text apply.**
    Every write of Claude and of the owner gets glossary spellings (D-062, Claude's only), the company placeholder and
    short surnames (REQ-012, REQ-015). "Alle Daten löschen" (REQ-011) deletes and counts the documents; the cleanup of
    company name and surnames (D-089) covers them.

## Out of scope

- Recognising by itself whether a solo recording is documentation; the owner decides.
- Taking a recording back out of a document once it is worked in: its content is spread over chapters, the owner edits them.
- Undoing topic notes, profile changes and lexicon entries of a recording that became documentation later.
- Putting the company name or full surnames back in, also not in the copy or the print view.
- Numbered placeholders for several companies ("[Firma 2]"): the app replaces only the names in `REDACT_TERMS`, all as
  "[Firma]" (REQ-012); names of other companies are stored as spoken.
- Sharing a document through a link, access for others, export as Word file.
- Audio, screenshots and attachments in a document.
- Editing the mind map itself or saving positions; it follows the chapters.
- Links between documents and tasks, topics, people or the lexicon.

## Success metric

- Use: documents with at least two recordings worked in, from `recordings.document_id` where `recordings.documented_at` is set.
- The question works: share of solo recordings the owner decided on before the time ran out, from
  `recordings.decided_by` (`owner`, `title` or `timeout`).
- Cost: input and output tokens per document recording where `llm_traces.call_type = 'documentation'`. Expected volume:
  only marked recordings, one run each; no budget in euros is set yet.

## Open questions

| Date | Question | Answer |
|------|----------|--------|
| 2026-12-22 | What if the title is not changed before the next poll? | Solo recordings wait for a decision, 24 hours at most (owner: "schreib REQ-017 so als Entwurf"). |
| 2026-12-22 | Should every solo recording be imported without waiting for a speaker name, not only `#doku`? Otherwise one that Plaud labels "Speaker 1" is held at Plaud for up to 7 days before the app can ask. | Yes: a name adds nothing with a single speaker (Claude's proposal, approved by the owner). Changes D-023 and D-024 for these recordings. |
| 2026-12-22 | Which company name goes into the copy? | None: the placeholder stays, so that a reader sees the information was handled with care (owner: "Lass Platzhalter drin. Ich will, dass man sieht, dass es nicht, dass das sinnvoll mit den Informationen umgegangen wurde."). |

## Tests

All in `app/tests/`, names `test_req_017_...`:

| Criteria | File |
|----------|------|
| 1, 3, 4, 5, 7, and the rules of 2 and 6 | `test_documentation_intake.py` |
| 8, 9, 10, 12, 18 (Claude's writes), the instructions of 11 and 13 | `test_documentation_run.py` |
| 10, 11, 13, 15, 16, 17 and the tasks of 6 | `test_documentation_service.py` |
| 2, 3, 6, 13 to 17, 18 (the owner's writes) | `test_documentation_web.py` |
| 18 (wipe, cleanup), columns | `test_wipe.py`, `test_redaction.py`, `test_migrations.py` |

The drawing of the mind map, its click and full screen (15) and the copy button (17) were checked once in Chromium, not
by an automated test. What Claude makes of a real recording is not tested: the runs in the tests are scripted.
