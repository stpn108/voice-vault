# REQ-016: A lexicon of the subjects of the conversations, explained in general terms and enriched by a run of its own

| | |
|---|---|
| **Status** | APPROVED (owner's yes in chat, 2026-12-10, developer mode) |
| **Date** | 2026-12-10 |
| **Requested by** | Dennis Winter |
| **Implemented in** | — (branch `claude/req-016-lexicon`) |
| **Related decisions** | D-017, D-032, D-057, D-062, D-072, D-079, D-082, D-088, D-089, D-090 |
| **Supersedes / superseded by** | — |

## Owner ask (verbatim)

> Können wir generell aus den Gesprächen so eine Art Glossary eben erstellen oder so ein so ein Themenarchiv, wo Dinge
> halt einfach erklärt werden. Das ist halt nochmal so ein extra Lauf mit der KI, die über die Gespräche rübergeht und
> halt nochmal eben so Dinge clustert. Aber ich fände es tatsächlich gut, dass man sich so inhaltlich in
> Anführungsstrichen weiterbilden kann für bestimmte Themen. Und eben unabhängig von wer es gesagt hat, sondern einfach
> generell. Ne? So, wenn irgendein Expertenthema kommt, dass das quasi weiter angereichert wird. Da muss man auch
> aufpassen, dass man die Themen nicht dupliziert. Das heißt, es muss ein Filter vorher eben stattfinden, der guckt,
> gibt es schon dieses Thema auf eine bestimmte Art formuliert oder sowas, dass das weiter ergänzt werden kann. Macht
> das Sinn?

> Nimm deine Vorschläge und schreib REQ-016 als Entwurf

(The second message takes Claude's proposals from the chat of 2026-12-10 as the answers to the open questions 1 to 3
below.)

**Scope.** `.claude/project.md` says the REQ-006 routine is the only analysis. This requirement adds a second one.
With the approval that non-goal names the lexicon run too; everything else in the non-goal stays.

## Goal

The app keeps a lexicon of the expert subjects that come up in the conversations ("Lexikon"). Each entry explains a
concept in general terms, independent of who said what: what it is, how it works, what the conversations said about
it, and what Claude adds from general knowledge, kept visibly apart. A run of its own reads the analysed recordings
and enriches existing entries instead of creating a second entry for the same subject under another name. The owner
reads the lexicon on a page of its own, corrects it, merges entries and removes what he does not want.

"Lexikon" is not the "Glossar" of spellings (D-062) and not the "Themen" (work threads with a timeline per recording
and per person).

## Acceptance criteria

The examples use invented content.

1. **Off without a key, or when switched off.**
   Given `ANTHROPIC_API_KEY` is empty or `KNOWLEDGE_ENABLED=false`, when the app starts, then it logs one line that
   the lexicon is off and never starts a lexicon run. With the key set and `KNOWLEDGE_ENABLED` not set, it is on.
   Example: `KNOWLEDGE_ENABLED=false` → log `Lexicon off: KNOWLEDGE_ENABLED is false`, no `llm_traces` row with call
   type `knowledge`.

2. **A run of its own, after the analysis.**
   Given the app container runs, then the lexicon job runs every `IMPORT_INTERVAL_MINUTES` in its own scheduler job,
   one run at a time, independent of the analysis job (REQ-007). A run takes the recordings that the analysis has
   marked analyzed, that are not discarded, that have no `recordings.knowledge_at` yet and that started within
   `ANALYSIS_LOOKBACK_DAYS`, oldest first, at most `KNOWLEDGE_MAX_RECORDINGS` (default 5). The tool
   `mark_recording_knowledge_done` sets `knowledge_at`. Only when none is left does it take older recordings, once the
   owner has started the catch-up (criterion 17). With none of either, the run ends without an API call.
   Example: recording 44 analyzed, 45 not yet analyzed, 46 discarded → the run handles 44 only; 45 comes in a later
   run once the analysis has marked it.

3. **Own instructions, own tools.**
   Given a run, then the model gets instructions of its own, stored in the code, and the ids of the recordings to
   handle. Its only tools are `get_recording`, `get_glossary`, `list_knowledge`, `get_knowledge`, `add_knowledge`,
   `update_knowledge` and `mark_recording_knowledge_done`, executed in the app the way REQ-007 criterion 4 executes
   tools. Every tool result is wrapped in ⟦ ⟧. The to-do routine of REQ-006 and REQ-007 gets none of the lexicon
   tools and its instructions do not change.
   Example: the model asks for `add_todo` in a lexicon run → tool error "unknown tool", the run goes on.

4. **Bounded cost, traced, failures as in REQ-007.**
   Given a run, then it uses `ANALYSIS_MODEL` and `ANALYSIS_EFFORT` and sends at most `KNOWLEDGE_MAX_REQUESTS`
   (default 20) requests; at the limit it stops with status `limit`. Every request is a row in `llm_traces` with call
   type `knowledge`, every run a row in `analysis_runs` with kind `knowledge` (existing rows get kind `analysis`).
   Failures are handled as REQ-007 criterion 8, with the mail subject "voice-vault: lexicon failed". The retry count
   only counts runs of the same kind.
   Example: two failed lexicon runs with recording 44 → 44 waits 24 hours for the lexicon; the analysis of recording
   47 is not held back.

5. **What an entry holds.**
   Given an entry, then it has a title (at most 120 characters), other names (none or more: abbreviations, the
   English or German form, other spellings; each at most 120 characters), a short definition (one or two sentences,
   at most 300 characters), "Aus den Gesprächen" (what the conversations said about the concept, in general terms, at
   most 2000 characters), "Ergänzt von Claude" (Claude's general explanation beyond the conversations, at most 3000
   characters), its sources (the recordings that contributed), when it last changed and by whom (`claude` or
   `owner`). The texts are in German.
   Example: title "Retrieval Augmented Generation", other names "RAG", definition "Ein Sprachmodell beantwortet Fragen
   mithilfe einer Suche in eigenen Dokumenten."

6. **Duplicate filter: the same name is refused.**
   Names are compared normalized: lower case; hyphens, dots, underscores and slashes count as spaces; runs of spaces
   count as one. Given the entry "Retrieval Augmented Generation" with the other name "RAG", when `add_knowledge` is
   called with the title "rag" or "Retrieval-Augmented Generation", or with an other name that is a title or other
   name of an existing entry, then it is refused: "exists as 'Retrieval Augmented Generation': use update_knowledge".
   `allow_similar` does not lift this. `update_knowledge` refuses an other name that another entry already holds.

7. **Duplicate filter: a similar name needs an explicit "new".**
   Given the entry above, when `add_knowledge` is called with the title "RAG-Architektur", then it is refused unless
   `allow_similar` is true: "similar to 'Retrieval Augmented Generation' (RAG): update that entry, or pass
   allow_similar if it is a different concept". Two normalized names are similar if (a) every word of the shorter is
   a word of the longer ("OAuth" and "OAuth 2.0", "RAG" and "RAG Architektur"), or (b) one is the initials of the
   other ("LLM" and "Large Language Model"), or (c) their `difflib` ratio is at least 0.85 ("Feature Store" and
   "Feature Stores", 0.96). The check runs against every title and other name.
   Example of not similar: "Feature Store" and "Vector Store" (0.72), "Prompt Caching" and "Prompt Engineering"
   (0.62).

8. **The model sees the whole list before it writes.**
   Given entries exist, when `list_knowledge` is called, then it returns every entry's title, other names and short
   definition, A to Z. Excluded titles (criterion 15) are only counted: "(3 further titles are excluded by the owner:
   record nothing about them)". The instructions say to call it once at the start of a run and to prefer
   `update_knowledge` on an entry whose subject matches, whatever its name.

9. **At most three new entries per recording.**
   Given three entries were created from recording 44, when `add_knowledge` is called a fourth time with
   `recording_id` 44, then it is refused: "limit of 3 new entries for recording 44 reached: update existing entries
   instead". `update_knowledge` has no such limit. Both need a `recording_id`, which joins the entry's sources. The
   instructions say: only concepts the conversation discussed in substance, not ones merely mentioned.

10. **An update rewrites a field as a whole; the old text is kept.**
    Given an entry, when `update_knowledge` is called with its title or one of its other names and any of definition,
    "Aus den Gesprächen", "Ergänzt von Claude" and further other names, then each given text replaces the old one as a
    whole, the old text is saved in `text_versions` (kind `knowledge`), and fields not given stay as they are.
    Example: "Aus den Gesprächen" of "RAG" is rewritten after recording 51 → the previous text is in `text_versions`,
    recording 51 is a source.

11. **Nothing about people or the company.**
    Given a write of Claude, then glossary spellings (D-062), the company placeholder (REQ-012) and short surnames
    (REQ-015) are applied as on every write. If a name or text then contains "[Firma]" or the name of a known person
    (a short form in `short_names` or the name of a person profile), the write is refused: "names a person or the
    company: the lexicon holds general knowledge only; company matters belong in topics".
    Example: "Anna B. hat RAG bei [Firma] eingeführt" → refused. "RAG verbindet ein Sprachmodell mit einer Suche in
    eigenen Dokumenten" → stored.

12. **The page "Lexikon".**
    Given entries exist, when the owner opens `/knowledge` (link "Lexikon" in the top bar), then he sees them A to Z
    with title, other names and short definition, and a search over titles, other names and texts that ignores case.
    An entry's page shows the three texts; "Ergänzt von Claude" is marked "Ergänzt von Claude, nicht aus den
    Gesprächen" and set apart visually. The sources are listed with date and title, each linking to its recording; a
    discarded recording shows as "verworfene Aufnahme" without a link. The page says when the entry last changed and
    whether by Claude or by him.

13. **The owner corrects.**
    Given an entry's page, when the owner changes the title, the other names or a text and leaves the field, then it
    is saved (as D-032), with the old text in `text_versions` and `owner` as last author. The duplicate rule of
    criterion 6 applies to his names too and shows a notice instead of saving. A later run may rewrite his text, as
    with person profiles (D-057); his version stays in `text_versions`.

14. **The owner merges two entries.**
    Given the entries "Retrieval Augmented Generation" (A) and "RAG-Architektur" (B), when the owner merges B into A
    on B's page (POST, CSRF, confirmation), then B's title and other names become other names of A, B's sources join
    A's, each of B's texts is appended to A's text of the same kind after a blank line (cut at the field's limit, the
    full text saved in `text_versions`), and B is deleted. The log records both ids.

15. **The owner deletes or excludes an entry.**
    Given an entry, when the owner deletes it (POST, CSRF, confirmation), then the entry, its other names and its
    sources are gone. With "Nicht wieder anlegen" its title stays as an excluded title: `add_knowledge` with that
    title or a name similar to it (criterion 7) is refused with "excluded by the owner: record nothing about it", and
    `allow_similar` does not lift this. The page lists the excluded titles and the owner can release one again.

16. **Delete-all and the cleanup cover the lexicon.**
    Given entries, when the owner uses "Alle Daten löschen" (REQ-011), then the lexicon tables are empty and the page
    counted them before. Given the cleanup of company name and surnames (D-089), then it rewrites the lexicon's names
    and texts as well.

17. **The owner catches up on every stored recording once.**
    Given stored recordings older than `ANALYSIS_LOOKBACK_DAYS` that are not discarded and have no `knowledge_at`,
    when the owner opens "Verwaltung → Lexikon nachholen" (`/admin/knowledge`), then the page shows how many there are
    and how many hours of conversation they hold, and nothing starts. When he presses "Nachholen starten" (POST, CSRF),
    then from the next run on, every lexicon run that has no new recording left (criterion 2) takes up to
    `KNOWLEDGE_MAX_RECORDINGS` of them, oldest first, whether the analysis ever marked them or not, within the same
    request limit. The page then shows how many are left, and "Anhalten" stops the catch-up after the current run;
    starting again goes on where it stopped. When none is left, the page says so. New recordings always come first.
    Example: 480 older recordings, 5 per run, a run every 10 minutes and no new recordings → about 16 hours; a new
    recording imported meanwhile is read in the next run, before the next five older ones.

## Out of scope

- Embeddings, vector search or any other external service: the duplicate filter works on names and on Claude reading
  the list (D-090).
- Discarded recordings: their transcripts are gone; they are not read, also not by the catch-up.
- An estimate of the catch-up's cost in euros; the page shows the number of recordings and hours, the cost is read in
  the Anthropic Console.
- Any change to the to-do routine, its tools or its instructions.
- Claude deleting or merging entries; only the owner does that.
- Links between lexicon entries and topics, tasks or people; a mind map of the lexicon.
- Checking "Ergänzt von Claude" for correctness: it is marked as Claude's, not verified.
- A first name on its own in a text ("Anna hat erklärt …") is not caught by criterion 11; the instructions forbid
  names anyway.
- Discarding a recording does not change entries already written from it, as with topic notes; the source then shows
  as "verworfene Aufnahme".
- An export of the lexicon.

## Success metric

- Enrichment: share of entries with sources from at least two recordings, from `knowledge_sources`
  (`count(distinct recording_id) >= 2` per entry over `count(*)` of `knowledge_entries`). It should grow week by week.
- Cost: input and output tokens per day where `llm_traces.call_type = 'knowledge'`, next to the same numbers for
  `analysis`.
- Catch-up done: `select count(*) from recordings where knowledge_at is null and discarded_at is null and started_at <
  now() - <look-back>` reaches 0 after the owner started it.

## Open questions

| Date | Question | Answer |
|------|----------|--------|
| 2026-12-10 | 1. Only what the conversations said, or may Claude add general knowledge? | Claude may add, kept apart in "Ergänzt von Claude" and marked on the page (Claude's proposal; owner: "Nimm deine Vorschläge"). |
| 2026-12-10 | 2. When does a subject get an entry? | Only when a conversation discussed it in substance, at most 3 new entries per recording (Claude's proposal, taken by the owner). |
| 2026-12-10 | 3. General knowledge and company matters strictly apart? | Yes: general knowledge only; company matters stay in the topics; criterion 11 refuses texts with "[Firma]" or a person's name (Claude's proposal, taken by the owner). |
| 2026-12-10 | 4. Also over all recordings already stored, or only new ones? | All (owner: "für alle"). A catch-up the owner starts under "Verwaltung", after the new recordings, criterion 17. It costs about the input tokens of all those transcripts once more. |
| 2026-12-10 | Name of the feature? | "Lexikon" (Claude's choice): "Glossar" is taken by the spellings (D-062). |

## Tests

<Filled in at IMPLEMENTED: test file and test names per criterion.>
