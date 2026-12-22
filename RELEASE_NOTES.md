# Release Notes

User-facing changes, newest first. Rules: `.claude/release-notes.md`.

## v0.69 — 2026-12-22

- **DE:** Neu in der Kopfleiste: „Dokus“. Aus Aufnahmen, in denen nur Du sprichst, baut Claude eine gegliederte Dokumentation, zum Beispiel eine Übergabe, mit Themengebieten, Unterkapiteln, eigener Mindmap und offenen Fragen.
- **EN:** New in the top bar: "Docs". From recordings in which only you speak, Claude builds a structured documentation, for example a handover, with subject areas, sub-chapters, its own mind map and open questions.
- **DE:** Nenne die Aufnahme in Plaud „#doku Übergabe CRM“, dann geht sie direkt in diese Dokumentation. Weitere Aufnahmen mit demselben Titel ergänzen sie.
- **EN:** Name the recording "#doku CRM handover" in Plaud and it goes straight into that documentation. Further recordings with the same title add to it.
- **DE:** Ohne „#doku“ fragt die App bei Aufnahmen mit nur einer Person nach und wartet bis zu 24 Stunden, bevor sie normal auswertet. Auf einen Sprechernamen wartet sie dort nicht mehr.
- **EN:** Without "#doku" the app asks about recordings with only one person and waits up to 24 hours before the ordinary analysis. It no longer waits for a speaker name there.
- **DE:** Auf der Seite jeder Aufnahme gibt es „Als Dokumentation verwenden“, auch nachträglich. Daraus entstandene offene Aufgaben kannst Du dabei verwerfen.
- **EN:** Every recording's page has "Use as documentation", also later on. You can drop open tasks that came from it in the same step.
- **DE:** Du kannst jedes Kapitel ändern, verschieben und löschen und die Dokumentation kopieren oder drucken. „[Firma]“ und gekürzte Nachnamen bleiben darin stehen.
- **EN:** You can change, move and delete every chapter and copy or print the documentation. "[Firma]" and shortened surnames stay in it.
- **DE:** Lexikon und Dokumentation lassen sich jetzt über die `.env` begrenzen oder abschalten. Beim Lexikon hatten diese Einstellungen bisher keine Wirkung.
- **EN:** Lexicon and documentation can now be limited or switched off in `.env`. For the lexicon these settings had no effect until now.

## v0.68 — 2026-12-10

- **DE:** Neu in der Kopfleiste: „Lexikon“. Claude erklärt dort Fachbegriffe aus Deinen Gesprächen allgemein und ohne Namen, mit dem, was gesagt wurde, und getrennt davon dem, was Claude ergänzt.
- **EN:** New in the top bar: "Lexicon". Claude explains expert terms from your conversations there in general terms and without names, with what was said and, set apart, what Claude adds.
- **DE:** Jede neue Aufnahme ergänzt bestehende Einträge, statt einen Begriff unter anderem Namen ein zweites Mal anzulegen.
- **EN:** Each new recording adds to existing entries instead of creating a term a second time under another name.
- **DE:** Einträge kannst Du bearbeiten, zusammenführen und löschen; gelöschte Begriffe lassen sich dauerhaft ausschließen.
- **EN:** You can edit, merge and delete entries; deleted terms can be excluded for good.
- **DE:** Unter „Verwaltung → Lexikon nachholen“ kommen auch die älteren Aufnahmen ins Lexikon, wenn Du es startest.
- **EN:** "Administration → Lexicon catch-up" adds the older recordings to the lexicon once you start it.

## v0.65 — 2026-12-02

- **DE:** Der Name Deiner Firma landet nicht mehr in der Datenbank: Jede Schreibweise, die Du in der `.env` unter `REDACT_TERMS` einträgst, wird vor dem Speichern zu „[Firma]“, auch in dem, was Claude oder Du schreibst.
- **EN:** Your company's name no longer lands in the database: every spelling you list under `REDACT_TERMS` in `.env` becomes "[Firma]" before it is stored, also in what Claude or you write.
- **DE:** Nachnamen werden vor dem Speichern gekürzt: „Anna Becker“ wird „Anna B.“, eine zweite Anna B. bekommt „Anna Br.“. Wer zuerst da war, behält die kürzere Form. Dafür braucht es einmal `REDACT_KEY` in der `.env`.
- **EN:** Surnames are shortened before they are stored: "Anna Becker" becomes "Anna B.", a second Anna B. gets "Anna Br.". Who came first keeps the shorter form. This needs `REDACT_KEY` in `.env` once.
- **DE:** Unter „Verwaltung → Firma und Nachnamen“ siehst Du, wie viel in den älteren Daten noch ersetzt werden muss, und bereinigst es mit einem Klick.
- **EN:** "Administration → Company and surnames" shows how much of the older data still needs replacing and cleans it with one click.

## v0.64 — 2026-11-27

- **DE:** Links oben in der Kopfleiste steht jetzt auch das Tresor-Symbol statt des Punkts.
- **EN:** The top bar now shows the vault icon at the left instead of the dot.

## v0.63 — 2026-11-27

- **DE:** Im „Report“ zeigt die Auswahl einer Person ihren Report sofort, ohne Klick auf „Anzeigen“. Kopiert wird über ein kleines Symbol oben rechts in der Liste.
- **EN:** In the "Report", picking a person shows their report at once, without clicking "Show". Copying is a small icon at the top right of the list.
- **DE:** voice-vault hat jetzt ein eigenes Symbol im Browser-Tab: eine Tresortür mit Sprachwelle.
- **EN:** voice-vault now has its own icon in the browser tab: a vault door with a voice wave.

## v0.62 — 2026-11-27

- **DE:** Der „Report“ zeigt jetzt zuerst, was in den letzten 7 Tagen erledigt wurde. Ein Knopf „Kopieren“ legt die ganze Liste als Text in die Zwischenablage, fertig zum Einfügen in Chat oder Mail.
- **EN:** The "Report" now starts with what was finished in the last 7 days. A "Copy" button puts the whole list into the clipboard as text, ready to paste into a chat or a mail.

## v0.61 — 2026-11-27

- **DE:** Neue Seite „Report“: eine schlichte Liste der Titel Deiner offenen Aufgaben, getrennt nach „In Arbeit“ und „Offen“, zum Vorlesen oder Kopieren im Meeting. Über die Auswahl oben siehst Du dasselbe für eine andere Person, dort mit dem, was sie Dir zugesagt hat.
- **EN:** New page "Report": a plain list of the titles of your unfinished tasks, split into "In progress" and "Open", to read out or copy in a meeting. The selection at the top shows the same for another person, with what they promised you.

## v0.59 — 2026-11-26

- **DE:** Plaud hat Dein Konto auf seine Version 4.0 umgestellt, seitdem kamen keine Aufnahmen mehr an. voice-vault spricht jetzt mit der neuen Plaud-Schnittstelle, gespeicherte Aufnahmen bleiben ihren Gegenstücken bei Plaud zugeordnet.
- **EN:** Plaud moved your account to its version 4.0, and since then no recordings came in. voice-vault now talks to the new Plaud interface; stored recordings stay matched to their counterparts at Plaud.

## v0.58 — 2026-11-25

- **DE:** Unter „Verwaltung“ gibt es jetzt „Alle Daten löschen“. Die Seite zeigt vorher, was alles gelöscht wird, und fragt noch einmal nach. Die Plaud-Anmeldung bleibt, neue Aufnahmen kommen weiter herein.
- **EN:** "Administration" now has "Delete all data". The page first shows everything that goes and asks once more. The Plaud login stays, new recordings keep coming in.

## v0.57 — 2026-11-19

- **DE:** Die Kopfleiste ist jetzt auf allen Seiten so breit wie bei „Aufgaben“ und „Personen“; das Menü springt beim Seitenwechsel nicht mehr.
- **EN:** The top bar is now as wide on every page as on "Tasks" and "People"; the menu no longer jumps when changing pages.

## v0.56 — 2026-11-19

- **DE:** Jede Person hat jetzt eine kurze Liste „Absprachen“: was Ihr vereinbart oder geklärt habt, auch wenn keine Aufgabe daraus entsteht. Die Auswertung hält sie nach jedem Gespräch aktuell, höchstens 15 Punkte, und Du kannst sie auf der Seite der Person korrigieren.
- **EN:** Every person now has a short list "Agreements": what you two agreed on or settled, even if no task comes out of it. The analysis keeps it current after every conversation, at most 15 points, and you can correct it on the person's page.
- **DE:** Neue Seite „Personen“: eine Karte je Person mit letztem Gespräch, Deinen Aufgaben mit ihr (offen und in Arbeit), ihren Zusagen, Überfälligem, den nächsten Punkten und den neuesten Absprachen. Ein Suchfeld findet eine Person über den Namen.
- **EN:** New page "People": one card per person with the last conversation, your tasks with them (open and in progress), their promises, what is overdue, the next points and the latest agreements. A search field finds a person by name.
- **DE:** Das Board kann die Zeilen jetzt auch nach Person bilden. So siehst Du je Person, in welchem Zustand die Aufgaben sind.
- **EN:** The board can now form its rows by person, so you see per person what state the tasks are in.

## v0.55 — 2026-11-19

- **DE:** Liegt eine verknüpfte Aufgabe im Board außerhalb des Bildschirms oder in einer eingeklappten Zeile, zeigt ein Etikett am Bildrand ihren Namen, und die Linie führt dorthin. Ein Klick auf die 🔗-Zahl einer Karte hält die Linien beim Scrollen fest, ein Klick auf ein Etikett springt zur Aufgabe.
- **EN:** If a linked task on the board is off screen or in a folded row, a label at the edge of the screen shows its name and the line leads there. A click on the 🔗 number of a card keeps the lines while scrolling, a click on a label jumps to the task.

## v0.54 — 2026-11-19

- **DE:** Die App öffnet jetzt mit den Aufgaben als Board: Spalten für Offen, In Arbeit und Erledigt, Zeilen für die Priorität, kompakte Karten zum Ziehen. Zeilen lassen sich einklappen oder nach Thema bilden, Filter zeigen Überfälliges, diese Woche Fälliges und Neues.
- **EN:** The app now opens with the tasks as a board: columns for open, in progress and done, rows for the priority, compact cards you can drag. Rows fold or can be formed by topic, filters show what is overdue, due this week and new.
- **DE:** „Tabelle“ zeigt dieselben offenen Aufgaben mit einer Zeile je Aufgabe.
- **EN:** "Table" shows the same unfinished tasks with one line per task.
- **DE:** Die Aufnahmen stehen jetzt im Menü unter „Aufnahmen“ und sind nicht mehr die Startseite.
- **EN:** The recordings are now in the menu under "Recordings" and no longer the home page.

## v0.52 — 2026-11-18

- **DE:** Mit einem Anthropic-API-Key wertet der Server neue Aufnahmen selbst aus, wenige Minuten nach dem Import: Aufgaben, Zusagen, Themennotizen, Personenprofile und Tagesübersicht wie bisher, ohne Scheduled Task in claude.ai.
- **EN:** With an Anthropic API key the server analyses new recordings itself, a few minutes after the import: tasks, promises, topic notes, person profiles and the daily overview as before, without a scheduled task in claude.ai.

## v0.1 — 2026-10-06

- **DE:** Neue Plaud-Aufnahmen werden alle 10 Minuten in die Datenbank auf dem eigenen Server importiert und geprüft. Das Löschen bei Plaud ist zunächst ausgeschaltet und wird nur protokolliert.
- **EN:** New Plaud recordings are imported into the database on your own server every 10 minutes and verified. Deleting at Plaud is off at first and only logged.
