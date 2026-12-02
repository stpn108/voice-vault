# REQ-015: Surnames are shortened to the fewest letters that keep people apart, before anything is stored

| | |
|---|---|
| **Status** | APPROVED (owner's answers in chat, 2026-12-02, developer mode; built together with REQ-012) |
| **Date** | 2026-12-02 |
| **Requested by** | Dennis Winter |
| **Implemented in** | — (branch `claude/req-014-report-copy-and-done`) |
| **Related decisions** | D-034, D-044, D-057, D-062, D-082, D-088, D-089 |
| **Supersedes / superseded by** | — |

## Owner ask (verbatim)

> Können wir auch Nachnamen filtern? Nur der erste Buchstabe von Nachnamen soll erhalten bleiben. Wenn es den schon
> gibt, dann die ersten beiden. Usw.

> 1. ja 2. ja 3. ja, bau beides zusammen

(The answers to the open questions of REQ-012 and REQ-015, given together on 2026-12-02.)

Asked as a follow-up to REQ-012 (company name replaced before storing), which is still a draft. Both share the
replacement at the import and on Claude's writes, and are built together.

## Goal

No surname of a known person lands in the database. "Anna Becker" is stored as "Anna B." from the first import on,
everywhere: speaker labels, task people, profiles, and the texts. A second Anna whose surname also starts with B gets
one letter more, so the two stay apart, and every person keeps the short form they got first. The database keeps no
full name, only a keyed fingerprint of it, so it can neither show a name nor confirm a guess.

## Acceptance criteria

The examples use invented people.

1. **The first person keeps the shortest form; a later one gets letters until it is unique.**
   Given no one is known yet, when recordings with the speakers "Anna Becker", then "Anna Braun", then
   "Anna Brandt", then "Bernd Becker" are imported in this order, then they are stored as "Anna B.", "Anna Br.",
   "Anna Bra." and "Bernd B.". Importing "Anna Becker" again later still gives "Anna B.".
   A name of one word ("Anna") and Plaud's "Speaker 2" stay as they are. The last word is the surname; a hyphenated
   surname counts as one word ("Eva Müller-Lüdenscheidt" → "Eva M."); the words before it stay ("Ludwig van Beethoven" →
   "Ludwig van B."). If every prefix of the surname is taken, a number follows ("Anna B. 2"); the full surname is
   never stored.
2. **Only fingerprints are kept.**
   Given `REDACT_KEY` in `.env` (one random value, set once, shared with REQ-012), then table `short_names` holds per
   person the HMAC-SHA256 of the normalized full name (lower case, single spaces), the HMAC of the normalized surname,
   the short form and `created_at`. No column, log line or backup holds a full name or a surname.
   Given `REDACT_KEY` is not set, then names are stored as Plaud sends them and the log says
   `Surname shortening off: REDACT_KEY missing`.
3. **Speaker labels are shortened at the import.**
   Given a recording with the speakers "Anna Becker" and "Speaker 2", when it is imported, then `segments.speaker` is
   "Anna B." and "Speaker 2". The speaker-name rule (D-023) counts "Anna B." as named.
4. **The texts are shortened too.**
   Given the speakers above and the summary "Anna Becker stellt vor, Frau Becker fragt nach", when the recording is
   imported, then the summary is "Anna B. stellt vor, Frau B. fragt nach". A known person's full name becomes their
   short form; their surname alone becomes the same letters ("Becker" → "B.", "Braun" → "Br."). This holds for the
   title, the summary and the transcript, also for known people who do not speak in this recording, found by
   fingerprint, not by a list in clear text.
5. **Claude writes short forms.**
   Given the analysis, when Claude writes a name or a text with a known full name or surname (task title, details,
   people, notes, profiles, overviews, glossary suggestions), then the short form is stored. This runs after the
   glossary (D-062), so a glossary entry cannot bring a full name back.
6. **What the owner types is shortened too.**
   Given the owner writes "Anna Becker anrufen" as a task title, or renames a person to "Anna Becker" under
   "Verwaltung → Personen", then "Anna B. anrufen" and "Anna B." are stored.
7. **Data already stored can be cleaned once.**
   Given stored full names, when the owner starts the cleanup (the same button as REQ-012 criterion 9), then every
   named speaker label is given its short form in the order the people first appeared, and every full name and known
   surname is replaced in the tables of REQ-012 criterion 9 and in `todos.people`, `person_profiles.name`,
   `person_topic_notes`, `person_topic_hidden`, `person_map_nodes` and `excluded_people`, so an excluded person stays
   excluded. Task history (`todo_events`) is rewritten, not added to, so the old names do not survive in it. Glossary
   terms are shortened; their aliases for the surname are deleted. Two stored people who end up with the same short
   form cannot happen, because the order of first appearance decides. A second run changes nothing.

## Out of scope

- Plaud. Its speaker library and transcripts keep the full names until the recording is deleted there.
- People who are only mentioned and never were a named speaker: their surnames are not known and stay in the text.
- First names.
- Surnames that are also ordinary words ("Koch", "Wolf") are shortened in the text wherever they stand as a word,
  once that person is known. There is no way to tell the cook from Mr Koch without reading the sentence.
- Undoing a short form; the full name is not kept.
- Host logs, PostgreSQL's write-ahead log and the backups of the last 7 days, as in REQ-012.

## Success metric

`select count(*) from segments where speaker ~ ' [^ ]{2,}$' and speaker !~ '\.$'` (a last word of two or more letters
without a dot) is 0 for recordings imported after the switch, apart from unnamed speakers and one-word names.

## Open questions

| Date | Question | Answer |
|------|----------|--------|
| 2026-12-02 | Who keeps "Anna B." when a second Anna B. appears? | The first one; the newcomer gets one letter more (owner: "Wenn es den schon gibt, dann die ersten beiden"). |
| 2026-12-02 | 1. Shorten surnames in the texts too (criterion 4), or only in the name fields? | Texts too (owner). |
| 2026-12-02 | 2. Clean the data already stored (criterion 7)? Same question as REQ-012 criterion 9. | Yes (owner). |
| 2026-12-02 | Also what the owner types (criterion 6)? | Yes (owner). |

## Tests

<Filled in at IMPLEMENTED: test file and test names per criterion.>