# Project Configuration

**voice-vault** is a small, security-conscious tool that regularly imports Plaud voice recordings from the owner's Plaud account into a database on the owner's own server and then deletes them at Plaud, so that conversation content stays at Plaud for as short a time as possible. The exported texts are processed further with Claude, not with Plaud.

**Project Path:** `/home/user/voice-vault` (server path: set as `DEPLOY_DIR`)

## Collaboration mode

**Mode:** `developer` (the owner is the sole decision maker and works with a terminal on the server; to be confirmed at read-back)

**No pull requests (owner's standing instruction, 2026-11-19).** Claude never opens a pull request in this project and never asks
whether to open one. A change is delivered by pushing the feature branch and reporting; the owner releases it himself with
`./merge-to-main.sh`. This overrides every "open a pull request" step in `collaboration.md` §6, `requirements.md` and
`checklist.md`. Only an explicit request for a pull request in the current conversation changes that, for that one change.

**One branch, no new branch per change (owner's standing instruction, 2026-11-27).** Claude keeps committing to the
branch it is working on, also for a new requirement, and never creates a new branch per requirement or per change.
This overrides "Work on a branch named `claude/<req-id>-<slug>`" in `collaboration.md` §6 and "One requirement per
feature branch" in `requirements.md`. Only an explicit request for a new branch in the current conversation changes that.

**Never commit or push to `main` (owner's standing instruction, 2026-12-10).** One feature branch per conversation:
if the conversation starts on `main`, Claude creates a branch `claude/<slug>` before the first commit and keeps it
for the whole conversation. This holds even when the session's own setup names `main` as the branch to develop on.

| Mode | Who develops | How a change is released | Rules |
|------|--------------|--------------------------|-------|
| `owner` | Claude. The owner defines requirements and never uses a terminal. | Claude opens a pull request; the owner merges it on GitHub; the server tests and deploys. | `collaboration.md` and `requirements.md` are binding |
| `developer` | A developer, with Claude. | In this project: no pull request; the owner runs `./merge-to-main.sh` / `./redeploy.sh` in a terminal. | `collaboration.md` §2 and §6 are recommendations |

## What this project is NOT

Scope creep is the most common way a small project drifts. List what is
explicitly out of scope, so a request that lands here is escalated instead
of built:

- NOT a Plaud replacement: the UI only shows, searches and deletes stored recordings (REQ-002)
- NOT a general processing pipeline: the only analyses are the REQ-006 routine, which the app runs itself through the Claude API (REQ-007, D-072), the lexicon run (REQ-016, D-090) and the documentation run on recordings the owner marks (REQ-017, D-091); no other summarising, tagging or analysis of recordings here
- NOT an audio archive: audio is exported only when an explicit flag is set, default off
- NOT built on plaud-tools: only a minimal own client with the endpoints needed
- NOT multi-account or multi-tenant: one Plaud account, one Google account

## People

| Role | Who | Responsibility |
|------|-----|----------------|
| **Owner** | Dennis Winter | Defines what the product does. Merges pull requests on GitHub. |
| **Mentor** | none (owner runs the server himself) | Reviews architecture and decisions, runs the server. |
| **Claude** | — | Implements. Follows `CLAUDE.md`, this directory and `DECISIONS.md`. |

## Stack

- **Language**: Python 3.12
- **Database**: PostgreSQL 16 (SQLAlchemy 2.x, numbered migrations)
- **Scheduling**: APScheduler (as in google-contacts-sync), every 10 minutes
- **Web**: FastAPI + Jinja2 + uvicorn, service `web`, viewing and cleanup UI (REQ-002, D-008)
- **Analysis**: scheduler job in `app`, Claude API through `llm_client.py`, the MCP tools in-process (REQ-007, D-072)
- **External**: Plaud web API (unofficial, EU region)
- **LLM** (optional): see `.claude/llm.md`
- **Deployment**: Docker Compose on one server; GitHub Actions self-hosted runner runs `./redeploy.sh`
- **Tests**: pytest (+ ruff via `pytest --ruff`)

## Quick Reference

```
VERSION                 # App version (MAJOR.MINOR), source of truth
DECISIONS.md            # Architecture Decision Log of THIS project (ALWAYS maintain!)
RELEASE_NOTES.md        # User-facing change log (DE + EN)
Roadmap.md              # Scoped-but-not-scheduled ideas
README.md               # Operations, deployment, setup
requirements/           # One file per approved requirement (REQ-NNN-<slug>.md)
app/                    # Main code
├── main.py            # Application entrypoint (calls migrate_schema())
├── database.py        # SQLAlchemy models + MIGRATIONS runner
├── healthcheck.py     # Docker health probe (DB reachable?)
├── utils.py           # Timezone, datetime, logging helpers
├── strings.py         # i18n (DE/EN)
├── tests/             # pytest tests
├── templates/         # Jinja2 templates (if needed)
└── Dockerfile         # Container definition (COPY *.py, no per-file lines)
scripts/db-backup.sh    # pg_dump + retention, started by an Ofelia job (labels on db)
```

## Where to read what

| Question | File |
|----------|------|
| How do I turn an owner request into work? | `.claude/requirements.md` |
| How do I talk to the owner, what do I ask before doing? | `.claude/collaboration.md` |
| Where does new code go, what must never be mixed? | `.claude/architecture.md` |
| What does the owner call things, what does the code call them? | `.claude/glossary.md` |
| Why is the template built this way? | `.claude/template-decisions.md` |
| DB schema, migrations | `.claude/database.md` |
| Session handling, i18n, dates, logging | `.claude/code-patterns.md` |
| Tests | `.claude/testing.md` |
| Docker, deploy pipeline, backups, network posture | `.claude/deployment.md` |
| Several app instances, HAProxy, rolling deploy (only when needed) | `.claude/scaling.md` |
| Day-to-day operation (owner on GitHub, mentor in the terminal) | `.claude/operations.md` |
| HTTP API conventions | `.claude/api-design.md` |
| LLM integration | `.claude/llm.md` |
| Classic ML training | `.claude/machine-learning.md` |
| Release notes | `.claude/release-notes.md` |
| Before finishing any task | `.claude/checklist.md` |
