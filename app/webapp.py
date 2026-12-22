"""
Web UI to view, search and discard stored recordings (REQ-002, D-008).

No login: the port is bound to 127.0.0.1 and reached through the owner's SSH tunnel.
Instead the app defends against a hostile web page in the owner's browser:
host header check (DNS rebinding), CSRF token plus Origin check on every state
change, escaped output and a strict Content-Security-Policy.
"""
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Iterator, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from access_log import AccessLogMiddleware
import recording_service as svc
import task_board
import todo_service as todos
import briefing_service
import documentation_intake as intake
import documentation_service as documentation
import redaction
import glossary_admin
import glossary_service as glossary
import knowledge_service as knowledge
import people_admin
import person_service
import stats_service
import task_links
import topic_admin
import wipe_service
import redaction_admin
from config import Config, load_config
import plaud_auth
from database import Document, KnowledgeEntry, PlaudSession, Topic, engine, migrate_schema
from markdown_lite import render_markdown
from strings import get_text
from utils import LOCAL_TZ, now_utc, setup_logging

setup_logging()
log = logging.getLogger(__name__)

# Per process unless UI_SECRET is set: forms from before a restart are rejected.
CSRF_SECRET = (os.getenv("UI_SECRET") or secrets.token_hex(32)).encode()
LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
# Scripts only from this server's own /static files (no inline code, D-027); fetch only to this server; images (the
# favicon) only from this server (D-086).
CSP = ("default-src 'none'; script-src 'self'; connect-src 'self'; img-src 'self'; style-src 'unsafe-inline'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
STATIC_DIR = Path(__file__).resolve().parent / "static"
TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
MAX_ID = svc.MAX_ID  # ids beyond the database column are rejected before they reach a query


def csrf_token() -> str:
    return hmac.new(CSRF_SECRET, b"discard", hashlib.sha256).hexdigest()


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def get_config() -> Config:
    return load_config()


def cfg_lang() -> str:
    return load_config().ui_lang


@asynccontextmanager
async def lifespan(app: FastAPI):
    migrate_schema()
    yield


cfg_at_start = load_config()
WIP_LIMIT = 20  # tasks shown in the "in progress" reminder of every page (D-028)


def load_in_progress(request: Request, session: Session = Depends(get_session)) -> None:
    """Every page shows the owner's tasks in progress as a reminder in the header."""
    if request.method == "GET":
        request.state.in_progress = _in_progress(session)
        request.state.solo_waiting = intake.waiting_count(session, now_utc())
        request.state.wip_count = todos.counts(session)["in_progress"]
        (request.state.plaud_expiry, request.state.plaud_warn_seconds,
         request.state.plaud_rejected) = plaud_expiry(session, load_config())


def plaud_expiry(session: Session, cfg: Config) -> tuple:
    """(expiry, seconds before it a warning is due, rejected by Plaud) of the Plaud credential that keeps the
    import running (D-064, D-068); expiry None if unknown. Same rule as the job: the refresh token, or the access
    token if there is none. A refresh token renews itself, so it warns only once expired or rejected. Only the
    date leaves here."""
    row = session.get(PlaudSession, 1)
    refresh = row.refresh_token if row else cfg.plaud_refresh_token
    token = refresh or (row.access_token if row else cfg.plaud_token)
    exp = plaud_auth.token_expiry(token) if token else None
    expiry = dt.datetime.fromtimestamp(exp, tz=dt.timezone.utc) if exp is not None else None
    return expiry, 0 if refresh else cfg.token_warn_days * 86400, bool(row and row.rejected_at)


def _in_progress(session: Session) -> list:
    rows = todos.list_todos(session, now_utc(), status="in_progress", limit=WIP_LIMIT)[0]
    return [{"id": row.id, "title": row.title} for row in rows]


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan,
              dependencies=[Depends(load_in_progress)])
app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS + list(cfg_at_start.ui_allowed_hosts))
templates = Jinja2Templates(directory=str(TEMPLATE_DIR))
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _localtime(value) -> str:
    return value.astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M")


def _hms(ms) -> str:
    total = int((ms or 0) // 1000)
    return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _mmss(ms) -> str:
    if ms is None:
        return ""
    total = int(ms // 1000)
    return f"{total // 60:02d}:{total % 60:02d}"


templates.env.filters.update(localtime=_localtime, hms=_hms, mmss=_mmss, md=render_markdown)


def secure(response):
    response.headers["Content-Security-Policy"] = CSP
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    # "no-referrer" would make browsers send `Origin: null` with every form post. "same-origin" sends
    # no referrer to other sites either, but our own forms carry their real origin.
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next):
    return secure(await call_next(request))


app.add_middleware(AccessLogMiddleware)  # added last = outermost: sees every request and its final status (D-070)


@app.exception_handler(StarletteHTTPException)
async def error_page(request: Request, exc: StarletteHTTPException) -> HTMLResponse:
    """A readable page instead of bare JSON; the status code stays."""
    cfg = load_config()
    key = {403: "ui_error_forbidden", 404: "ui_error_not_found"}.get(exc.status_code, "ui_error_invalid")
    return render(request, cfg, "error.html", status_code=exc.status_code, headline=get_text(key, cfg.ui_lang),
                  detail=str(exc.detail) if exc.status_code in (400, 409) else "")


@app.exception_handler(RequestValidationError)
async def invalid_input_page(request: Request, exc: RequestValidationError) -> HTMLResponse:
    cfg = load_config()
    return render(request, cfg, "error.html", status_code=400, headline=get_text("ui_error_invalid", cfg.ui_lang),
                  detail="")


@app.exception_handler(Exception)
async def unexpected_error_page(request: Request, exc: Exception) -> HTMLResponse:
    """The outermost handler sits outside the middleware, so the security headers are set here too."""
    log.error("Unhandled error on %s %s: %s", request.method, request.url.path, type(exc).__name__)
    return secure(HTMLResponse("<!doctype html><title>Error</title><p>Internal Server Error</p>", status_code=500))


def render(request: Request, cfg: Config, name: str, status_code: int = 200, **context) -> HTMLResponse:
    def t(key: str, **kwargs) -> str:
        return get_text(key, cfg.ui_lang, **kwargs)
    immediate = cfg.min_age_minutes <= 60 and cfg.permanent_delete_after_hours == 0
    plaud_note = t(
        ("ui_discard_plaud_now" if immediate else "ui_discard_plaud_on") if cfg.delete_enabled else "ui_discard_plaud_off",
        min_age_hours=cfg.min_age_minutes // 60, wait_hours=cfg.permanent_delete_after_hours,
    )
    expiry = getattr(request.state, "plaud_expiry", None)
    days_left = (expiry - now_utc()).total_seconds() / 86400 if expiry else None
    context.update(t=t, lang=cfg.ui_lang, csrf=csrf_token(), plaud_note=plaud_note,
                   plaud_expiry=expiry if getattr(request.state, "plaud_rejected", False) or (
                       days_left is not None and days_left * 86400 < getattr(
                           request.state, "plaud_warn_seconds", cfg.token_warn_days * 86400)) else None,
                   plaud_rejected=getattr(request.state, "plaud_rejected", False),
                   plaud_days_left=days_left,
                   plaud_days_text=(f"{days_left:.1f}".replace(".", ",") if cfg.ui_lang == "de" else f"{days_left:.1f}")
                   if days_left is not None else "",
                   in_progress=getattr(request.state, "in_progress", []),
                   wip_count=getattr(request.state, "wip_count", 0),
                   solo_waiting=getattr(request.state, "solo_waiting", 0))
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def require_csrf(request: Request, token: str) -> None:
    """Reject state changes without our token or from another origin."""
    if not hmac.compare_digest(token or "", csrf_token()):
        raise HTTPException(status_code=403, detail="invalid csrf token")
    origin = request.headers.get("origin")
    fetch_site = request.headers.get("sec-fetch-site")
    # Some browsers send `Origin: null` for same-origin form posts (depends on the referrer policy). That is
    # trusted only when the browser itself says the request is same-origin: pages cannot set Sec-Fetch-Site.
    null_from_same_origin = origin == "null" and fetch_site == "same-origin"
    if origin and not null_from_same_origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        raise HTTPException(status_code=403, detail="origin mismatch")
    if fetch_site in ("cross-site", "same-site"):
        raise HTTPException(status_code=403, detail="cross-site request")


@app.get("/healthz")
def healthz(session: Session = Depends(get_session)):
    """Container health check: the database answers. Its own path, so the access log can skip it (D-070)."""
    session.execute(text("SELECT 1"))
    return JSONResponse({"status": "ok"})


@app.get("/")
def home():
    """The app opens with the task board (REQ-008, D-074)."""
    return RedirectResponse("/todos", status_code=307)


@app.get("/recordings", response_class=HTMLResponse)
def index(request: Request, q: str = Query("", max_length=200), cursor: str = Query("", max_length=200),
          session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    try:
        page = svc.list_recordings(session, now_utc(), _stability(cfg), q, cursor or None)
    except ValueError:
        raise HTTPException(status_code=400, detail="invalid cursor")
    return render(request, cfg, "list.html", page=page, q=q, sync=svc.sync_state(session, now_utc()),
                  last_sync=svc.last_sync_request(session))


@app.post("/sync")
def sync_now(request: Request, csrf: str = Form(""), session: Session = Depends(get_session)):
    """"Jetzt abholen": ask the app container for an import cycle now (D-041)."""
    require_csrf(request, csrf)
    svc.request_sync(session, now_utc())
    return RedirectResponse("/recordings", status_code=303)


@app.get("/sync/status")
def sync_status(session: Session = Depends(get_session)):
    """Polled by /static/sync.js while a fetch runs (D-045)."""
    return JSONResponse(svc.sync_state(session, now_utc()))


@app.get("/recordings/{recording_id}", response_class=HTMLResponse)
def detail(request: Request, recording_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], session: Session = Depends(get_session),
           cfg: Config = Depends(get_config)):
    found = svc.get_detail(session, recording_id)
    if found is None:
        raise HTTPException(status_code=404, detail="recording not found")
    rec, segments = found
    state = svc.recording_state(rec, now_utc(), _stability(cfg))
    return render(request, cfg, "detail.html", rec=rec, segments=segments, state=state,
                  document=session.get(Document, rec.document_id) if rec.document_id else None,
                  documents=documentation.list_documents(session), title_max=documentation.TITLE_MAX)


@app.post("/recordings/{recording_id}/unanalyze")
def recording_unanalyze(request: Request, recording_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], csrf: str = Form(""),
                        session: Session = Depends(get_session)):
    """Let the routine read the recording again."""
    require_csrf(request, csrf)
    try:
        todos.unmark_analyzed(session, recording_id)
    except todos.TodoError:
        raise HTTPException(status_code=404, detail="recording not found")
    return RedirectResponse(f"/recordings/{recording_id}", status_code=303)


@app.get("/recordings/{recording_id}/discard", response_class=HTMLResponse)
def discard_confirm(request: Request, recording_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], session: Session = Depends(get_session),
                    cfg: Config = Depends(get_config)):
    found = svc.get_detail(session, recording_id)
    if found is None:
        raise HTTPException(status_code=404, detail="recording not found")
    return render(request, cfg, "confirm_discard.html", rec=found[0])


@app.post("/recordings/{recording_id}/discard")
def discard_one(request: Request, recording_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], csrf: str = Form(""),
                session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    if not svc.discard(session, recording_id, now_utc()):
        raise HTTPException(status_code=404, detail="recording not found")
    return RedirectResponse("/recordings", status_code=303)


@app.get("/cleanup", response_class=HTMLResponse)
def cleanup_preview(request: Request, days: int = Query(90, ge=1, le=3650),
                    session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    ids = svc.older_than_ids(session, days, now_utc())
    return render(request, cfg, "cleanup.html", days=days, count=len(ids), fingerprint=svc.ids_fingerprint(ids),
                  changed=False)


@app.post("/cleanup")
def cleanup_run(request: Request, days: int = Form(..., ge=1, le=3650), expected_count: int = Form(...),
                fingerprint: str = Form(..., max_length=32), csrf: str = Form(""),
                session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    now = now_utc()
    ids = svc.older_than_ids(session, days, now)
    if len(ids) != expected_count or not hmac.compare_digest(svc.ids_fingerprint(ids), fingerprint):
        # The set changed since the owner looked at it (not just its size): show it again, discard nothing.
        return render(request, cfg, "cleanup.html", status_code=409, days=days, count=len(ids),
                      fingerprint=svc.ids_fingerprint(ids), changed=True)
    svc.discard_ids(session, ids, now)
    return RedirectResponse("/recordings", status_code=303)


def _stability(cfg: Config) -> int:
    return cfg.stability_minutes


# --- tasks, topics and overviews (REQ-006, D-013) -------------------------------------------
PEOPLE_AGREEMENTS_SHOWN = 3  # agreements on a card of the people dashboard; the person's page has all (REQ-010)
TODO_VIEWS = ("board", "table")  # how the owner's own unfinished tasks show (REQ-008)


def _todo_error(exc: todos.TodoError) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@app.get("/todos", response_class=HTMLResponse)
def todo_list(request: Request, status: str = Query("open", max_length=12), topic: str = Query("", max_length=120),
              person: str = Query("", max_length=todos.PERSON_MAX), kind: str = Query("mine", max_length=10),
              sort: str = Query("priority", max_length=10), view: str = Query("board", max_length=10),
              group: str = Query("priority", max_length=10), only: str = Query("", max_length=10),
              session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    if status not in todos.STATUSES or sort not in todos.SORTS or kind not in todos.KINDS or view not in TODO_VIEWS:
        raise HTTPException(status_code=400, detail="invalid status, sort, kind or view")
    today = now_utc().astimezone(LOCAL_TZ).date()
    # The owner's own unfinished tasks show as a board or as a table; every other list is the list (REQ-008).
    view = view if kind == "mine" and status == "open" else "list"
    board = None
    if view == "board":
        try:
            board = task_board.board(session, now_utc(), today, group=group, only=only, topic=topic or None, person=person or None)
        except task_board.BoardError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        rows, truncated = board.rows, board.truncated
    else:
        rows, truncated = todos.list_todos(session, now_utc(), status=status, topic=topic or None, person=person or None,
                                           kind=kind, limit=todos.LIST_LIMIT_MAX, sort=sort)
    # What others owe the owner is not started or put back, so that list has no "in progress" tab (D-038).
    statuses = [s for s in todos.STATUSES if kind == "mine" or s != "in_progress"]
    # "Wartet auf": who owes how much, as a bar of people to filter by (D-039).
    # Excluded people (D-044) are not shown in the list, neither in the bar nor as tags (D-055).
    hidden = todos.excluded_people(session)
    owed = Counter()
    if kind == "waiting":
        for row in todos.list_todos(session, now_utc(), kind="waiting", limit=todos.LIST_LIMIT_MAX)[0]:
            owed.update(n for n in row.people if n.lower() not in hidden)
    shown_people = {row.id: [n for n in row.people if n.lower() not in hidden] for row in rows}
    known = glossary.mapping(session)  # titles with a name that could mean several people get a mark (D-062)
    unclear = {row.id: glossary.ambiguous_words(known, "\n".join([row.title] + shown_people[row.id])) for row in rows}
    return render(request, cfg, "board.html" if board else "todos.html", rows=rows, unclear=unclear, truncated=truncated,
                  status=status, topic=topic, person=person, view=view, views=TODO_VIEWS, board=board, group=group, only=only,
                  groups=task_board.GROUPS, filters=task_board.FILTERS, columns=task_board.COLUMNS,
                  done_days=task_board.DONE_DAYS, fresh={row.id for row in rows if task_board.is_new(row, now_utc())},
                  kind=kind, kinds=todos.KINDS, kind_counts={k: todos.counts(session, k)["open"] for k in todos.KINDS},
                  sort=sort, sorts=todos.SORTS, today=today,
                  counts=todos.counts(session, kind), statuses=statuses, priorities=todos.PRIORITIES,
                  known_people=todos.known_people(session) if kind == "waiting" else [],
                  links=task_links.link_map(session, [r.id for r in rows]), shown_people=shown_people,
                  owed=sorted(owed.items(), key=lambda pair: (-pair[1], pair[0].lower())))


def _redactor(session: Session, cfg: Config) -> redaction.Redactor:
    """What the owner types is redacted like everything else before it is stored (REQ-012, REQ-015)."""
    return redaction.Redactor(session, redaction.settings(cfg))


@app.post("/todos")
def todo_add(request: Request, title: str = Form("", max_length=todos.TITLE_MAX), priority: int = Form(3),
             due: str = Form("", max_length=10), topic: str = Form("", max_length=todos.TOPIC_MAX),
             kind: str = Form("mine", max_length=10), person: str = Form("", max_length=todos.PERSON_MAX),
             csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    redactor = _redactor(session, cfg)
    person = redactor.name(person)  # names first, so the texts know a person named here for the first time
    title, topic = redactor.text(title), redactor.text(topic)
    try:
        todo = todos.create_todo(session, now_utc(), title=title, actor="owner", priority=priority,
                                 due=due or None, topic=topic or None, allow_similar=True, kind=kind,
                                 people=[person] if person.strip() else [])
    except todos.TodoError as exc:
        raise _todo_error(exc)
    return RedirectResponse(f"/todos/{todo.id}", status_code=303)


LINK_TARGET = re.compile(r"^\s*#?(\d{1,9})\b")  # "#12 Title" from the suggestion list, or a bare id


def _link_ids(a: int, target: str) -> tuple:
    found = LINK_TARGET.match(target or "")
    if not found:
        raise HTTPException(status_code=400, detail="pick a task from the list")
    return a, int(found.group(1))


@app.post("/todos/links")
def todo_link(request: Request, a: int = Form(..., ge=1, le=MAX_ID), b: str = Form(..., max_length=320),
              back: str = Form("", max_length=20), csrf: str = Form(""), session: Session = Depends(get_session)):
    """Link two tasks: a line drawn in the list (JSON) or a pick on the task page (D-047)."""
    require_csrf(request, csrf)
    first, second = _link_ids(a, b)
    try:
        created = task_links.link(session, now_utc(), first, second)
    except task_links.LinkError as exc:
        raise HTTPException(status_code=404 if "no task" in str(exc) else 400, detail=str(exc))
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "created": created})
    return RedirectResponse(f"/todos/{first}" if back == "detail" else "/todos/graph", status_code=303)


@app.post("/todos/links/remove")
def todo_unlink(request: Request, a: int = Form(..., ge=1, le=MAX_ID), b: str = Form(..., max_length=320),
                back: str = Form("", max_length=20), csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    first, second = _link_ids(a, b)
    try:
        removed = task_links.unlink(session, now_utc(), first, second)
    except task_links.LinkError as exc:
        raise HTTPException(status_code=404 if "no task" in str(exc) else 400, detail=str(exc))
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "removed": removed})
    return RedirectResponse(f"/todos/{first}" if back == "detail" else "/todos/graph", status_code=303)


@app.post("/todos/graph/layout")
def todo_graph_layout(request: Request, layout: str = Form(..., max_length=200_000), csrf: str = Form(""),
                      session: Session = Depends(get_session)):
    """Remember where the owner put Mindmap boxes and how big he made them (D-054)."""
    require_csrf(request, csrf)
    try:
        stored = task_links.save_layout(session, now_utc(), json.loads(layout))
    except (ValueError, task_links.LinkError) as exc:
        raise HTTPException(status_code=400, detail=f"invalid layout: {exc}")
    return JSONResponse({"ok": True, "stored": stored})


@app.get("/todos/graph", response_class=HTMLResponse)
def todo_graph(request: Request, done: int = Query(0, ge=0, le=1), topics: int = Query(0, ge=0, le=1),
               everything: int = Query(0, ge=0, le=1, alias="all"), waiting: int = Query(0, ge=0, le=1),
               focus: int = Query(0, ge=0, le=MAX_ID),
               session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """The tasks and their links as a graph (D-047)."""
    data = task_links.graph(session, done=bool(done), topics=bool(topics), everything=bool(everything),
                            waiting=bool(waiting))
    return render(request, cfg, "graph.html", data=data, done=done, topics=topics, everything=everything,
                  waiting=waiting, focus=focus)


@app.get("/todos/{todo_id}", response_class=HTMLResponse)
def todo_detail(request: Request, todo_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], session: Session = Depends(get_session),
                person: str = Query("", max_length=todos.PERSON_MAX), came_from: str = Query("", alias="from", max_length=10),
                cfg: Config = Depends(get_config)):
    found = todos.get_todo(session, now_utc(), todo_id)
    if found is None:
        raise HTTPException(status_code=404, detail="task not found")
    row, events = found
    undoable = events[0].id if events and events[0].kind in todos.UNDOABLE_KINDS else None
    speakers = todos.speakers_of(session, row.recording_id)
    # The speakers of the task's recording are offered as checkboxes; the people already named stay ticked.
    candidates = row.people + [s for s in speakers if s.lower() not in {p.lower() for p in row.people}]
    # Topics as tags (D-036): the task's topic first, then the busiest topics the routine may still use.
    allowed = [t.name for t, *_ in todos.list_topics(session) if not t.excluded]
    topic_candidates = ([row.topic] if row.topic else []) + [n for n in allowed if n.lower() != (row.topic or "").lower()]
    # Opened from a person's briefing or a person filter: the breadcrumb leads back there (D-040).
    via_person = next((p for p in row.people if p.lower() == " ".join(person.split()).lower()), None)
    linked = task_links.linked_to(session, row.id)
    targets = [r for r in todos.list_todos(session, now_utc(), status="open", kind="all", limit=todos.LIST_LIMIT_MAX)[0]
               if r.id != row.id and r.id not in {item[0] for item in linked}]
    return render(request, cfg, "todo.html", row=row, events=events, undoable=undoable, candidates=candidates, via_person=via_person,
                  via_waiting=came_from == "waiting", linked=linked, link_targets=targets,
                  topic_candidates=topic_candidates[:TOPIC_TAGS], known_topics=allowed,
                  speakers=speakers, known=todos.known_people(session), statuses=todos.STATUSES, priorities=todos.PRIORITIES,
                  unclear=glossary.ambiguous_words(glossary.mapping(session), "\n".join([row.title, row.detail] + row.people)))


@app.post("/todos/{todo_id}/clarify")
def todo_clarify(request: Request, todo_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                 word: str = Form(..., max_length=glossary.TERM_MAX), choice: str = Form(..., max_length=glossary.TERM_MAX),
                 csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """Pick who or what an ambiguous word means (D-062): replaced in title, description and people, logged."""
    require_csrf(request, csrf)
    found = todos.get_todo(session, now_utc(), todo_id)
    if found is None:
        raise HTTPException(status_code=404, detail="task not found")
    row = found[0]
    if choice not in glossary.mapping(session).get(" ".join(word.split()).lower(), []):
        raise HTTPException(status_code=400, detail="not a candidate for this word")
    people = [choice if p.lower() == word.lower() else glossary.resolve(session, p, word, choice) for p in row.people]
    redactor = _redactor(session, cfg)
    people = [redactor.name(p) for p in people]
    try:
        todos.update_todo(session, now_utc(), todo_id, actor="owner", note=redactor.text(f"'{word}' -> '{choice}'"),
                          title=redactor.text(glossary.resolve(session, row.title, word, choice)),
                          detail=redactor.text(glossary.resolve(session, row.detail, word, choice)), people=people)
    except todos.TodoError as exc:
        raise _todo_error(exc)
    return RedirectResponse(f"/todos/{todo_id}", status_code=303)


@app.post("/todos/{todo_id}")
def todo_edit(request: Request, todo_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], title: str = Form("", max_length=todos.TITLE_MAX),
              detail: str = Form("", max_length=todos.DETAIL_MAX), priority: int = Form(3),
              due: str = Form("", max_length=10), topic: str = Form("", max_length=todos.TOPIC_MAX),
              status: str = Form("open", max_length=12), people: list[str] = Form([]),
              people_more: str = Form("", max_length=400), topic_more: str = Form("", max_length=todos.TOPIC_MAX),
              csrf: str = Form(""), back: str = Form("", max_length=20), session: Session = Depends(get_session),
              cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    redactor = _redactor(session, cfg)
    names = [redactor.name(n) for n in people + people_more.split(",")]
    topic = redactor.text(topic_more.strip() or topic)
    title, detail = redactor.text(title), redactor.text(detail)
    before = todos.get_todo(session, now_utc(), todo_id)
    try:
        todos.update_todo(session, now_utc(), todo_id, actor="owner", title=title, detail=detail,
                          priority=priority, due=due, topic=topic, status=status, people=names)
    except todos.TodoError as exc:
        if "no task" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc))
        raise _todo_error(exc)
    if before is not None:  # the owner's corrections become spelling suggestions (D-062)
        glossary.learn(session, before[0].title, title, source=f"task:{todo_id}")
        glossary.learn(session, before[0].detail, detail, source=f"task:{todo_id}")
    if "application/json" in request.headers.get("accept", ""):
        # Saved in the background from the task page (D-032); the header reminder follows the status.
        return JSONResponse({"ok": True, "id": todo_id, "status": status, "wip": todos.counts(session)["in_progress"],
                             "counts": todos.counts(session, todos.get_todo(session, now_utc(), todo_id)[0].kind),
                             "in_progress": _in_progress(session), "detail_html": str(render_markdown(detail.strip()))})
    return RedirectResponse("/todos" if back == "list" else f"/todos/{todo_id}", status_code=303)


TOPIC_TAGS = 6  # topic tags offered on the task page; every other topic is suggested in the text field


@app.post("/todos/{todo_id}/topic")
def todo_topic(request: Request, todo_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
               topic: str = Form("", max_length=todos.TOPIC_MAX), csrf: str = Form(""),
               session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """Topic tag on the task page: a tap sets, replaces or (with nothing ticked) clears the topic (D-036)."""
    require_csrf(request, csrf)
    topic = _redactor(session, cfg).text(topic)
    try:
        todos.update_todo(session, now_utc(), todo_id, actor="owner", topic=topic)
    except todos.TodoError as exc:
        if "no task" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc))
        raise _todo_error(exc)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "topic": todos.get_todo(session, now_utc(), todo_id)[0].topic})
    return RedirectResponse(f"/todos/{todo_id}", status_code=303)


@app.post("/todos/{todo_id}/people")
def todo_people(request: Request, todo_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], people: list[str] = Form([]),
                csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """Tags on the task page: every tap saves the whole list at once (D-031)."""
    require_csrf(request, csrf)
    redactor = _redactor(session, cfg)
    people = [redactor.name(p) for p in people]
    try:
        todos.update_todo(session, now_utc(), todo_id, actor="owner", people=people)
    except todos.TodoError as exc:
        if "no task" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc))
        raise _todo_error(exc)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "people": todos.get_todo(session, now_utc(), todo_id)[0].people})
    return RedirectResponse(f"/todos/{todo_id}", status_code=303)


@app.post("/todos/{todo_id}/status")
def todo_status(request: Request, todo_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], status: str = Form("", max_length=12), csrf: str = Form(""),
                back: str = Form("", max_length=20), priority: Optional[int] = Form(None), session: Session = Depends(get_session)):
    """One-click check-off from the list. The page script asks for JSON and updates the list in place.
    A card dragged into another row of the board sends the row's priority along: one change, one undo (D-074)."""
    require_csrf(request, csrf)
    found = todos.get_todo(session, now_utc(), todo_id)
    previous = found[0].status if found else None
    try:
        todos.update_todo(session, now_utc(), todo_id, actor="owner", status=status,
                          priority=todos.UNSET if priority is None else priority)
    except todos.TodoError as exc:
        if "no task" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc))
        raise _todo_error(exc)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True, "id": todo_id, "status": status, "previous": previous,
                             "previous_priority": found[0].priority,
                             "counts": todos.counts(session, found[0].kind), "wip": todos.counts(session)["in_progress"],
                             "in_progress": _in_progress(session)})
    if back == "page" and request.headers.get("referer", "").startswith(f"{request.url.scheme}://{request.headers.get('host')}/"):
        return RedirectResponse(request.headers["referer"], status_code=303)
    if back == "list":
        return RedirectResponse("/todos?kind=waiting" if found and found[0].kind == "waiting" else "/todos", status_code=303)
    return RedirectResponse(f"/todos/{todo_id}", status_code=303)


@app.post("/todos/events/{event_id}/undo")
def todo_undo(request: Request, event_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    try:
        todo = todos.undo_event(session, now_utc(), event_id, actor="owner")
    except todos.TodoError as exc:
        raise _todo_error(exc)
    return RedirectResponse(f"/todos/{todo.id}", status_code=303)


@app.get("/people", response_class=HTMLResponse)
def people_dashboard(request: Request, sort: str = Query("recent", max_length=10), q: str = Query("", max_length=todos.PERSON_MAX),
                     session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """All people at a glance, one card each (REQ-010, D-077). A search that finds exactly one person opens that person."""
    if sort not in briefing_service.OVERVIEW_SORTS:
        raise HTTPException(status_code=400, detail="invalid sort")
    today = now_utc().astimezone(LOCAL_TZ).date()
    cards = briefing_service.overview(session, now_utc(), today, sort, q)
    if q.strip() and len(cards) == 1:
        return RedirectResponse(f"/person?name={quote(cards[0].name)}&from=people", status_code=303)
    return render(request, cfg, "persons.html", cards=cards, q=q.strip(), sort=sort, sorts=briefing_service.OVERVIEW_SORTS,
                  shown=PEOPLE_AGREEMENTS_SHOWN, names=todos.known_people(session))


@app.get("/report", response_class=HTMLResponse)
def report_page(request: Request, person: str = Query("", max_length=todos.PERSON_MAX), session: Session = Depends(get_session),
                cfg: Config = Depends(get_config)):
    """Titles of what the owner, or someone else, is working on, for a status update (REQ-013, D-083)."""
    names = todos.known_people(session)
    wanted = " ".join(person.split()).lower()
    found = next((n for n in names if n.lower() == wanted), None)
    if wanted and found is None:
        raise HTTPException(status_code=404, detail="unknown person")
    return render(request, cfg, "report.html", report=briefing_service.status_report(session, now_utc(), found),
                  names=names)


@app.get("/person", response_class=HTMLResponse)
def person_page(request: Request, name: str = Query(..., max_length=todos.PERSON_MAX), session: Session = Depends(get_session),
                came_from: str = Query("", alias="from", max_length=10), cfg: Config = Depends(get_config)):
    """Briefing before talking to someone (D-038). Opened from "Wartet auf", the breadcrumb leads back there (D-060)."""
    found = briefing_service.briefing(session, now_utc(), name)
    if found is None:
        raise HTTPException(status_code=404, detail="unknown person")
    excluded = found.name.lower() in todos.excluded_people(session)
    via_waiting = came_from == "waiting"
    graph = None if excluded else person_service.person_graph(session, now_utc(), found.name)
    if graph and via_waiting:
        for node in graph["nodes"]:
            if node["id"].startswith("t"):
                node["url"] += "&from=waiting"
    return render(request, cfg, "person.html", via_waiting=via_waiting, via_people=came_from == "people", b=found, today=now_utc().astimezone(LOCAL_TZ).date(),
                  days_since=(now_utc() - found.last_talk).days if found.last_talk else None, excluded=excluded,
                  profile=None if excluded else person_service.profile(session, found.name),
                  agreements=[] if excluded else person_service.agreement_list(person_service.profile(session, found.name)),
                  agreements_max=person_service.AGREEMENTS_MAX,
                  clusters=[] if excluded else person_service.clusters(session, found.name),
                  graph=graph)


@app.post("/person/profile")
def person_profile_save(request: Request, name: str = Form(..., max_length=todos.PERSON_MAX),
                        field: str = Form(..., max_length=20), value: str = Form("", max_length=4000),
                        csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """One field of the living profile, saved when the owner leaves it (D-057). `field` is a profile field
    or "topic:<id>" for the note on a shared topic."""
    require_csrf(request, csrf)
    value = _redactor(session, cfg).text(value)
    old = ""
    try:
        if field in ("role", "current_work", "next_points", "agreements"):
            found = person_service.profile(session, name)
            old = getattr(found, field) if found else ""
            person_service.update_profile(session, now_utc(), name, actor="owner", **{field: value})
        elif field.startswith("topic:") and field[6:].isdigit():
            topic = session.get(Topic, int(field[6:]))
            if topic is None:
                raise HTTPException(status_code=404, detail="unknown topic")
            old = next((n.note for t, n in person_service.clusters(session, name) if t.id == topic.id), "")
            person_service.set_topic_note(session, now_utc(), name, topic.name, value, actor="owner")
        else:
            raise HTTPException(status_code=400, detail="unknown field")
    except (person_service.PersonError, todos.TodoError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    glossary.learn(session, old, value, source="person")
    # The list of agreements comes back as stored, so the page can show it without a reload (REQ-009).
    if field == "agreements":
        return JSONResponse({"ok": True, "agreements": person_service.agreement_list(person_service.profile(session, name))})
    return JSONResponse({"ok": True})


@app.post("/person/topic/hide")
def person_topic_hide(request: Request, name: str = Form(..., max_length=todos.PERSON_MAX),
                      topic_id: int = Form(..., ge=1, le=MAX_ID), csrf: str = Form(""),
                      session: Session = Depends(get_session)):
    """Take a topic off a person (D-059): from the profile and the person's Mindmap."""
    require_csrf(request, csrf)
    try:
        people_admin.hide_topic(session, name, topic_id)
    except people_admin.PeopleError as exc:
        raise _people_error(exc)
    if "application/json" in request.headers.get("accept", ""):
        return JSONResponse({"ok": True})
    return RedirectResponse("/person?name=" + quote(name.strip()), status_code=303)


@app.post("/person/graph/layout")
def person_graph_layout(request: Request, name: str = Form(..., max_length=todos.PERSON_MAX),
                        layout: str = Form(..., max_length=200_000), csrf: str = Form(""),
                        session: Session = Depends(get_session)):
    """Remember where the owner put the boxes of a person's Mindmap and how big he made them (D-058)."""
    require_csrf(request, csrf)
    if not name.strip() or name.strip().lower() in todos.excluded_people(session):
        raise HTTPException(status_code=404, detail="unknown person")
    try:
        stored = task_links.save_layout(session, now_utc(), json.loads(layout), person=name.strip())
    except (ValueError, task_links.LinkError) as exc:
        raise HTTPException(status_code=400, detail=f"invalid layout: {exc}")
    return JSONResponse({"ok": True, "stored": stored})


@app.get("/stats", response_class=HTMLResponse)
def stats_page(request: Request, session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    return render(request, cfg, "stats.html", data=stats_service.figures(session, now_utc()),
                  priorities=todos.PRIORITIES)


# --- the lexicon (REQ-016, D-090) ------------------------------------------------------------
KNOWLEDGE_MESSAGES = ("merged", "deleted", "released")


@app.get("/knowledge", response_class=HTMLResponse)
def knowledge_list(request: Request, q: str = Query("", max_length=200), done: str = Query("", max_length=10),
                   session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    return render(request, cfg, "knowledge.html", q=q, rows=knowledge.list_entries(session, q),
                  excluded=knowledge.excluded_titles(session), done=done if done in KNOWLEDGE_MESSAGES else "")


@app.get("/knowledge/{entry_id}", response_class=HTMLResponse)
def knowledge_entry(request: Request, entry_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                    session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    row = knowledge.get_entry(session, entry_id)
    if row is None:
        raise HTTPException(status_code=404, detail="unknown entry")
    others = [other for other, _ in knowledge.list_entries(session) if other.entry.id != entry_id]
    return render(request, cfg, "knowledge_entry.html", row=row, others=others,
                  limits=knowledge.TEXT_LIMITS, title_max=knowledge.TITLE_MAX)


@app.post("/knowledge/{entry_id}/field")
def knowledge_field(request: Request, entry_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                    field: str = Form(..., max_length=20), value: str = Form("", max_length=4000), csrf: str = Form(""),
                    session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """One field of an entry, saved when the owner leaves it (criterion 13)."""
    require_csrf(request, csrf)
    if session.get(KnowledgeEntry, entry_id) is None:
        raise HTTPException(status_code=404, detail="unknown entry")
    try:
        knowledge.owner_update(session, now_utc(), entry_id, field, _redactor(session, cfg).text(value))
    except knowledge.NameTaken as exc:
        return JSONResponse({"ok": False, "error": get_text("ui_knowledge_name_taken", cfg.ui_lang, title=exc.title)},
                            status_code=400)
    except knowledge.KnowledgeError as exc:
        return JSONResponse({"ok": False, "error": get_text("ui_knowledge_invalid", cfg.ui_lang, reason=str(exc))},
                            status_code=400)
    return JSONResponse({"ok": True})


@app.post("/knowledge/{entry_id}/merge")
def knowledge_merge(request: Request, entry_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                    target_id: int = Form(..., ge=1, le=MAX_ID), csrf: str = Form(""),
                    session: Session = Depends(get_session)):
    """This entry goes into the entry `target_id` (criterion 14)."""
    require_csrf(request, csrf)
    try:
        knowledge.merge(session, now_utc(), entry_id, target_id)
    except knowledge.KnowledgeError:
        raise HTTPException(status_code=404, detail="unknown entry")
    return RedirectResponse(f"/knowledge/{target_id}", status_code=303)


@app.post("/knowledge/{entry_id}/delete")
def knowledge_delete(request: Request, entry_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                     exclude: str = Form("", max_length=1), csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    if knowledge.delete(session, entry_id, exclude=exclude == "1") is None:
        raise HTTPException(status_code=404, detail="unknown entry")
    return RedirectResponse("/knowledge?done=deleted", status_code=303)


@app.post("/knowledge/excluded/{excluded_id}/release")
def knowledge_release(request: Request, excluded_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], csrf: str = Form(""),
                      session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    if not knowledge.release(session, excluded_id):
        raise HTTPException(status_code=404, detail="unknown title")
    return RedirectResponse("/knowledge?done=released", status_code=303)


# --- documentation (REQ-017) ------------------------------------------------------------------
DocId = Annotated[int, PathParam(ge=1, le=MAX_ID)]


def _document_error(cfg: Config, exc: ValueError) -> JSONResponse:
    text = (get_text("ui_doc_title_taken", cfg.ui_lang, title=exc.title) if isinstance(exc, documentation.TitleTaken)
            else get_text("ui_doc_invalid", cfg.ui_lang, reason=str(exc)))
    return JSONResponse({"ok": False, "error": text}, status_code=400)


def _change_document(document_id: int, action, anchor: str = "") -> RedirectResponse:
    """Run one change of the owner and go back to the document."""
    try:
        action()
    except documentation.DocumentError as exc:
        raise HTTPException(status_code=404 if str(exc).startswith("no ") else 400, detail=str(exc))
    return RedirectResponse(f"/documents/{document_id}{anchor}", status_code=303)


@app.post("/recordings/{recording_id}/documentation")
def recording_documentation(request: Request, recording_id: DocId, document_id: str = Form("", max_length=10),
                            title: str = Form("", max_length=documentation.TITLE_MAX), csrf: str = Form(""),
                            session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """The recording goes into a document (criteria 2 and 6); tasks it already led to are shown next."""
    require_csrf(request, csrf)
    if svc.get_detail(session, recording_id) is None:
        raise HTTPException(status_code=404, detail="recording not found")
    try:
        doc = intake.make_documentation(session, now_utc(), recording_id,
                                        document_id=int(document_id) if document_id.isdecimal() else None,
                                        title=_redactor(session, cfg).text(title))
    except intake.IntakeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if documentation.tasks_from(session, recording_id):
        return RedirectResponse(f"/recordings/{recording_id}/tasks", status_code=303)
    return RedirectResponse(f"/documents/{doc.id}", status_code=303)


@app.post("/recordings/{recording_id}/conversation")
def recording_conversation(request: Request, recording_id: DocId, csrf: str = Form(""),
                           session: Session = Depends(get_session)):
    """"Normal auswerten": the next analysis run takes it."""
    require_csrf(request, csrf)
    try:
        intake.make_conversation(session, now_utc(), recording_id)
    except intake.IntakeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return RedirectResponse("/documents/waiting" if intake.waiting_count(session, now_utc())
                            else f"/recordings/{recording_id}", status_code=303)


@app.get("/recordings/{recording_id}/tasks", response_class=HTMLResponse)
def recording_tasks(request: Request, recording_id: DocId, session: Session = Depends(get_session),
                    cfg: Config = Depends(get_config)):
    """The unfinished tasks of a recording that became documentation later; none is ticked (criterion 6)."""
    found = svc.get_detail(session, recording_id)
    if found is None:
        raise HTTPException(status_code=404, detail="recording not found")
    rec = found[0]
    return render(request, cfg, "document_tasks.html", rec=rec, tasks=documentation.tasks_from(session, recording_id),
                  next_url=f"/documents/{rec.document_id}" if rec.document_id else f"/recordings/{rec.id}")


@app.post("/recordings/{recording_id}/tasks")
def recording_tasks_drop(request: Request, recording_id: DocId,
                         todo_id: Annotated[list[int], Form()] = [], csrf: str = Form(""),
                         session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    found = svc.get_detail(session, recording_id)
    if found is None:
        raise HTTPException(status_code=404, detail="recording not found")
    documentation.drop_tasks(session, now_utc(), recording_id, todo_id, get_text("ui_doc_tasks_note", cfg.ui_lang))
    document_id = found[0].document_id
    return RedirectResponse(f"/documents/{document_id}" if document_id else f"/recordings/{recording_id}",
                            status_code=303)


@app.get("/documents", response_class=HTMLResponse)
def documents_page(request: Request, session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    return render(request, cfg, "documents.html", rows=documentation.list_documents(session))


@app.get("/documents/waiting", response_class=HTMLResponse)
def documents_waiting(request: Request, session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """The recordings that wait for the owner's decision (criterion 2)."""
    return render(request, cfg, "documents_waiting.html", rows=intake.waiting(session, now_utc()),
                  documents=documentation.list_documents(session), title_max=documentation.TITLE_MAX)


def _view(session: Session, document_id: int) -> documentation.DocumentView:
    view = documentation.get_view(session, document_id)
    if view is None:
        raise HTTPException(status_code=404, detail="unknown document")
    return view


def _closing_line(cfg: Config) -> str:
    """Tells the reader that names were replaced on purpose; empty if nothing is replaced (criterion 17)."""
    return get_text("ui_doc_closing", cfg.ui_lang) if cfg.redact_terms or cfg.redact_key else ""


@app.get("/documents/{document_id}", response_class=HTMLResponse)
def document_page(request: Request, document_id: DocId, session: Session = Depends(get_session),
                  cfg: Config = Depends(get_config)):
    view, closing = _view(session, document_id), _closing_line(cfg)
    return render(request, cfg, "document.html", view=view, map=documentation.map_data(view),
                  copy_plain=documentation.markdown(view, closing=closing),
                  copy_questions=documentation.markdown(view, get_text("ui_doc_questions", cfg.ui_lang), closing),
                  title_max=documentation.TITLE_MAX, overview_max=documentation.OVERVIEW_MAX,
                  body_max=documentation.BODY_MAX, question_max=documentation.QUESTION_MAX)


@app.get("/documents/{document_id}/print", response_class=HTMLResponse)
def document_print(request: Request, document_id: DocId, questions: str = Query("", max_length=1),
                   session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    return render(request, cfg, "document_print.html", view=_view(session, document_id), questions=questions == "1",
                  closing=_closing_line(cfg))


@app.post("/documents/{document_id}/field")
def document_field(request: Request, document_id: DocId, field: str = Form(..., max_length=20),
                   value: str = Form("", max_length=2 * documentation.BODY_MAX), csrf: str = Form(""),
                   session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """Title or overview, saved when the owner leaves the field (criterion 16)."""
    require_csrf(request, csrf)
    change = {"title": documentation.rename, "overview": documentation.set_overview}.get(field)
    if change is None:
        raise HTTPException(status_code=400, detail="unknown field")
    try:
        change(session, now_utc(), document_id, _redactor(session, cfg).text(value))
    except documentation.DocumentError as exc:
        return _document_error(cfg, exc)
    return JSONResponse({"ok": True})


@app.post("/documents/{document_id}/chapters/{chapter_id}/field")
def chapter_field(request: Request, document_id: DocId, chapter_id: DocId, field: str = Form(..., max_length=20),
                  value: str = Form("", max_length=2 * documentation.BODY_MAX), csrf: str = Form(""),
                  session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    if field not in ("title", "text"):
        raise HTTPException(status_code=400, detail="unknown field")
    try:
        documentation.update_chapter(session, now_utc(), document_id, chapter_id,
                                     **{field: _redactor(session, cfg).text(value)})
    except documentation.DocumentError as exc:
        return _document_error(cfg, exc)
    return JSONResponse({"ok": True})


@app.post("/documents/{document_id}/chapters")
def chapter_add(request: Request, document_id: DocId, title: str = Form(..., max_length=documentation.TITLE_MAX),
                parent_id: int = Form(0, ge=0, le=MAX_ID), csrf: str = Form(""),
                session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    return _change_document(document_id, lambda: documentation.add_chapter(
        session, now_utc(), document_id, title=_redactor(session, cfg).text(title), parent_id=parent_id or None),
        "#chapters")


@app.post("/documents/{document_id}/chapters/{chapter_id}/move")
def chapter_move(request: Request, document_id: DocId, chapter_id: DocId, to: str = Form(..., max_length=10),
                 csrf: str = Form(""), session: Session = Depends(get_session)):
    """`to`: "up" or "down" among its siblings, or the id of another subject area (0: top level)."""
    require_csrf(request, csrf)
    if to in ("up", "down"):
        def action():
            documentation.step_chapter(session, now_utc(), document_id, chapter_id, -1 if to == "up" else 1)
    elif to.isdecimal():
        def action():
            documentation.move_chapter(session, now_utc(), document_id, chapter_id, parent_id=int(to) or None)
    else:
        raise HTTPException(status_code=400, detail="unknown place")
    return _change_document(document_id, action, f"#chapter-{chapter_id}")


@app.post("/documents/{document_id}/chapters/{chapter_id}/delete")
def chapter_delete(request: Request, document_id: DocId, chapter_id: DocId, csrf: str = Form(""),
                   session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    return _change_document(document_id, lambda: documentation.delete_chapter(session, now_utc(), document_id,
                                                                              chapter_id), "#chapters")


@app.post("/documents/{document_id}/questions")
def question_add(request: Request, document_id: DocId, text: str = Form(..., max_length=documentation.QUESTION_MAX),
                 csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    return _change_document(document_id, lambda: documentation.add_question(
        session, now_utc(), document_id, _redactor(session, cfg).text(text), by="owner"), "#questions")


@app.post("/documents/{document_id}/questions/{question_id}")
def question_status(request: Request, document_id: DocId, question_id: DocId, status: str = Form(..., max_length=10),
                    csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    return _change_document(document_id, lambda: documentation.set_question_status(
        session, now_utc(), document_id, question_id, status), "#questions")


@app.post("/documents/{document_id}/delete")
def document_delete(request: Request, document_id: DocId, csrf: str = Form(""),
                    session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    try:
        documentation.delete_document(session, document_id)
    except documentation.DocumentError:
        raise HTTPException(status_code=404, detail="unknown document")
    return RedirectResponse("/documents", status_code=303)


# --- administration (D-034) -------------------------------------------------------------------
# Every admin tool is one entry here and gets a tile on /admin. A new tool: add an entry, its routes
# under /admin/..., its template and strings.
ADMIN_TOOLS = [
    {"path": "/admin/people", "title": "ui_admin_people", "text": "ui_admin_people_text"},
    {"path": "/admin/plaud", "title": "ui_admin_plaud", "text": "ui_admin_plaud_text"},
    {"path": "/admin/glossary", "title": "ui_admin_glossary", "text": "ui_admin_glossary_text"},
    {"path": "/cleanup", "title": "ui_cleanup", "text": "ui_admin_cleanup_text"},
    {"path": "/admin/redact", "title": "ui_redact", "text": "ui_admin_redact_text"},
    {"path": "/admin/knowledge", "title": "ui_knowledge_catchup", "text": "ui_admin_knowledge_text"},
    {"path": "/admin/wipe", "title": "ui_wipe", "text": "ui_admin_wipe_text"},
]
GLOSSARY_MESSAGES = ("added", "accepted", "rejected", "saved", "deleted")


def _expiry(token):
    exp = plaud_auth.token_expiry(token) if token else None
    return dt.datetime.fromtimestamp(exp, tz=dt.timezone.utc) if exp is not None else None


@app.get("/admin/plaud", response_class=HTMLResponse)
def admin_plaud(request: Request, done: str = Query("", max_length=10), error: str = Query("", max_length=20),
                session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """Plaud access (D-066): until when the stored tokens are valid, and a field for a new refresh token."""
    row = session.get(PlaudSession, 1)
    return render(request, cfg, "plaud.html", has_row=row is not None,
                  has_refresh=bool(row and row.refresh_token), refresh_expiry=_expiry(row.refresh_token if row else ""),
                  access_expiry=_expiry(row.access_token if row else ""), renewed_at=row.refreshed_at if row else None,
                  env_seed=bool(cfg.plaud_refresh_token or cfg.plaud_token), now=now_utc(),
                  done=done if done == "saved" else "", error=error if error in ("unreadable", "expired", "older") else "")


@app.post("/admin/plaud")
def admin_plaud_save(request: Request, refresh_token: str = Form(..., max_length=8000), csrf: str = Form(""),
                     session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    token = plaud_auth.clean_pasted_token(refresh_token)
    exp = plaud_auth.token_expiry(token) if token else None
    if exp is None:
        return RedirectResponse("/admin/plaud?error=unreadable", status_code=303)
    if exp <= now_utc().timestamp():
        return RedirectResponse("/admin/plaud?error=expired", status_code=303)
    stored = session.get(PlaudSession, 1)
    stored_token = stored.refresh_token if stored else ""
    stored_exp, stored_iat, new_iat = (plaud_auth.token_expiry(stored_token or ""), plaud_auth.issued_at(stored_token or ""),
                                       plaud_auth.issued_at(token))
    if (stored_exp and stored_exp > now_utc().timestamp() and stored_iat and new_iat and new_iat < stored_iat):
        return RedirectResponse("/admin/plaud?error=older", status_code=303)  # D-067: it would replace a newer one
    plaud_auth.store_owner_refresh_token(session, token)
    svc.request_sync(session, now_utc())  # the next cycle proves the token works
    return RedirectResponse("/admin/plaud?done=saved", status_code=303)


@app.get("/admin/glossary", response_class=HTMLResponse)
def admin_glossary(request: Request, done: str = Query("", max_length=10), session: Session = Depends(get_session),
                   cfg: Config = Depends(get_config)):
    """Spellings (D-062): suggestions from the owner's corrections and from Claude, and the confirmed terms."""
    return render(request, cfg, "glossary.html", suggestions=glossary_admin.open_suggestions(session),
                  terms=glossary.terms(session), ambiguous=glossary_admin.ambiguous_spellings(session),
                  done=done if done in GLOSSARY_MESSAGES else "")


def _glossary_action(request: Request, csrf: str, action, done: str):
    require_csrf(request, csrf)
    try:
        action()
    except glossary.GlossaryError as exc:
        raise HTTPException(status_code=404 if "unknown" in str(exc) else 400, detail=str(exc))
    return RedirectResponse(f"/admin/glossary?done={done}", status_code=303)


@app.post("/admin/glossary/suggestion")
def admin_glossary_suggestion(request: Request, suggestion_id: int = Form(..., ge=1, le=MAX_ID),
                              decision: str = Form(..., max_length=10), csrf: str = Form(""),
                              session: Session = Depends(get_session)):
    if decision not in ("accept", "reject"):
        raise HTTPException(status_code=400, detail="unknown decision")
    action = glossary_admin.accept if decision == "accept" else glossary_admin.reject
    return _glossary_action(request, csrf, lambda: action(session, suggestion_id),
                            "accepted" if decision == "accept" else "rejected")


@app.post("/admin/glossary/term")
def admin_glossary_term(request: Request, canonical: str = Form(..., max_length=glossary.TERM_MAX),
                        aliases: str = Form("", max_length=2000), hint: str = Form("", max_length=glossary.HINT_MAX),
                        csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    redactor = _redactor(session, cfg)
    canonical, hint, aliases = redactor.text(canonical), redactor.text(hint), redactor.text(aliases)
    return _glossary_action(request, csrf, lambda: glossary_admin.add_term(session, canonical, hint, aliases), "added")


@app.post("/admin/glossary/term/{term_id}")
def admin_glossary_term_edit(request: Request, term_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                             canonical: str = Form(..., max_length=glossary.TERM_MAX),
                             hint: str = Form("", max_length=glossary.HINT_MAX), add_alias: str = Form("", max_length=2000),
                             csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    redactor = _redactor(session, cfg)
    canonical, hint, add_alias = redactor.text(canonical), redactor.text(hint), redactor.text(add_alias)

    def run():
        glossary_admin.update_term(session, term_id, canonical, hint)
        for alias in [a for a in add_alias.split(",") if a.strip()]:
            glossary_admin.add_alias(session, term_id, alias)
    return _glossary_action(request, csrf, run, "saved")


@app.post("/admin/glossary/term/{term_id}/alias/remove")
def admin_glossary_alias_remove(request: Request, term_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                                alias: str = Form(..., max_length=glossary.TERM_MAX), csrf: str = Form(""),
                                session: Session = Depends(get_session)):
    return _glossary_action(request, csrf, lambda: glossary_admin.remove_alias(session, term_id, alias), "saved")


@app.post("/admin/glossary/term/{term_id}/delete")
def admin_glossary_term_delete(request: Request, term_id: Annotated[int, PathParam(ge=1, le=MAX_ID)],
                               csrf: str = Form(""), session: Session = Depends(get_session)):
    return _glossary_action(request, csrf, lambda: glossary_admin.delete_term(session, term_id), "deleted")
PEOPLE_MESSAGES = ("renamed", "deleted", "assigned", "excluded", "allowed", "restored")


def _people_error(exc: people_admin.PeopleError) -> HTTPException:
    return HTTPException(status_code=404 if "unknown" in str(exc) or "no recording" in str(exc) else 400,
                         detail=str(exc))


@app.get("/admin", response_class=HTMLResponse)
def admin_index(request: Request, cfg: Config = Depends(get_config)):
    return render(request, cfg, "admin.html", tools=ADMIN_TOOLS)


def _wipe_page(request: Request, cfg: Config, session: Session, changed: bool) -> HTMLResponse:
    found = wipe_service.counts(session)
    return render(request, cfg, "confirm_wipe.html", status_code=409 if changed else 200, found=found,
                  fingerprint=wipe_service.fingerprint(found), empty=not any(found.values()), changed=changed)


@app.get("/admin/wipe", response_class=HTMLResponse)
def admin_wipe_confirm(request: Request, session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """Ask before deleting all data (REQ-011); this page deletes nothing."""
    return _wipe_page(request, cfg, session, changed=False)


@app.post("/admin/wipe")
def admin_wipe(request: Request, fingerprint: str = Form(..., max_length=32, pattern="^[0-9a-f]+$"), csrf: str = Form(""),
               session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    if not hmac.compare_digest(wipe_service.fingerprint(wipe_service.counts(session)), fingerprint):
        # Something changed since the owner looked at the numbers: show them again, delete nothing (D-079).
        return _wipe_page(request, cfg, session, changed=True)
    wipe_service.wipe_all(session, now_utc())
    return RedirectResponse("/admin/wipe", status_code=303)


@app.get("/admin/redact", response_class=HTMLResponse)
def admin_redact_confirm(request: Request, done: str = Query("", max_length=1), session: Session = Depends(get_session),
                         cfg: Config = Depends(get_config)):
    """What the cleanup of the stored data would change (REQ-012, REQ-015); counted and rolled back, nothing is
    changed by this page."""
    privacy = redaction.settings(cfg)
    counts = redaction_admin.cleanup(session, privacy, apply=False)
    return render(request, cfg, "redact.html", counts=counts, total=sum(counts.values()), terms=len(privacy.terms),
                  key=bool(privacy.key), done=done == "1")


@app.post("/admin/redact")
def admin_redact(request: Request, csrf: str = Form(""), session: Session = Depends(get_session),
                 cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    redaction_admin.cleanup(session, redaction.settings(cfg), apply=True)
    return RedirectResponse("/admin/redact?done=1", status_code=303)


def _lookback_start(cfg: Config) -> dt.datetime:
    return now_utc() - dt.timedelta(days=cfg.analysis_lookback_days)


@app.get("/admin/knowledge", response_class=HTMLResponse)
def admin_knowledge(request: Request, session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    """How many older recordings the lexicon has not read; starting shows nothing changes here (criterion 17)."""
    status = knowledge.catchup_status(session, _lookback_start(cfg))
    hours = f"{status.hours:.1f}".replace(".", ",") if cfg.ui_lang == "de" else f"{status.hours:.1f}"
    return render(request, cfg, "knowledge_catchup.html", status=status, hours=hours,
                  lookback_days=cfg.analysis_lookback_days, per_run=cfg.knowledge_max_recordings)


@app.post("/admin/knowledge")
def admin_knowledge_set(request: Request, action: str = Form(..., max_length=5), csrf: str = Form(""),
                        session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    try:
        knowledge.set_catchup(session, now_utc(), action)
    except knowledge.KnowledgeError:
        raise HTTPException(status_code=400, detail="unknown action")
    return RedirectResponse("/admin/knowledge", status_code=303)


@app.get("/admin/people", response_class=HTMLResponse)
def admin_people(request: Request, done: str = Query("", max_length=10), session: Session = Depends(get_session),
                 cfg: Config = Depends(get_config)):
    return render(request, cfg, "people.html", people=people_admin.people(session), orphans=people_admin.orphans(session),
                  hidden=people_admin.hidden_pairs(session),
                  known=todos.known_people(session), done=done if done in PEOPLE_MESSAGES else "")


@app.post("/admin/people/rename")
def admin_people_rename(request: Request, old: str = Form(..., max_length=todos.PERSON_MAX),
                        new: str = Form(..., max_length=todos.PERSON_MAX), csrf: str = Form(""),
                        session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    try:
        people_admin.rename_person(session, now_utc(), old, _redactor(session, cfg).name(new))
    except (people_admin.PeopleError, todos.TodoError) as exc:
        raise _people_error(exc) if isinstance(exc, people_admin.PeopleError) else _todo_error(exc)
    return RedirectResponse("/admin/people?done=renamed", status_code=303)


@app.post("/admin/people/exclude")
def admin_people_exclude(request: Request, name: str = Form(..., max_length=todos.PERSON_MAX), excluded: str = Form("1"),
                         csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    try:
        people_admin.set_person_excluded(session, name, excluded == "1")
    except people_admin.PeopleError as exc:
        raise _people_error(exc)
    return RedirectResponse("/admin/people?done=" + ("excluded" if excluded == "1" else "allowed"), status_code=303)


@app.get("/admin/people/delete", response_class=HTMLResponse)
def admin_people_delete_confirm(request: Request, name: str = Query(..., max_length=todos.PERSON_MAX),
                                session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    found = people_admin.person(session, name)
    if found is None:
        raise HTTPException(status_code=404, detail="unknown name")
    return render(request, cfg, "confirm_delete_person.html", person=found)


@app.post("/admin/people/delete")
def admin_people_delete(request: Request, name: str = Form(..., max_length=todos.PERSON_MAX),
                        expected_tasks: int = Form(..., ge=0), expected_segments: int = Form(..., ge=0),
                        csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    found = people_admin.person(session, name)
    if found is None:
        raise HTTPException(status_code=404, detail="unknown name")
    if (found.tasks, found.segments) != (expected_tasks, expected_segments):
        raise HTTPException(status_code=409, detail=get_text("ui_changed_since", cfg_lang()))
    people_admin.delete_person(session, now_utc(), found.name)
    return RedirectResponse("/admin/people?done=deleted", status_code=303)


@app.post("/admin/people/topic-restore")
def admin_people_topic_restore(request: Request, name: str = Form(..., max_length=todos.PERSON_MAX),
                               topic_id: int = Form(..., ge=1, le=MAX_ID), csrf: str = Form(""),
                               session: Session = Depends(get_session)):
    """Put a topic back on a person (D-059)."""
    require_csrf(request, csrf)
    people_admin.show_topic(session, name, topic_id)
    return RedirectResponse("/admin/people?done=restored", status_code=303)


@app.post("/admin/people/assign")
def admin_people_assign(request: Request, recording_id: int = Form(..., ge=1, le=MAX_ID),
                        label: str = Form("", max_length=255), name: str = Form(..., max_length=todos.PERSON_MAX),
                        csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    try:
        people_admin.assign_speaker(session, recording_id, label, _redactor(session, cfg).name(name))
    except people_admin.PeopleError as exc:
        raise _people_error(exc)
    return RedirectResponse("/admin/people?done=assigned", status_code=303)


TOPIC_SORTS = ("activity", "name", "open")


@app.get("/topics", response_class=HTMLResponse)
def topic_list(request: Request, sort: str = Query("activity", max_length=10), session: Session = Depends(get_session),
               cfg: Config = Depends(get_config)):
    if sort not in TOPIC_SORTS:
        raise HTTPException(status_code=400, detail="invalid sort")
    topics = todos.list_topics(session)
    if sort == "activity":
        topics.sort(key=lambda row: row[3], reverse=True)
    elif sort == "name":
        topics.sort(key=lambda row: row[0].name.lower())
    return render(request, cfg, "topics.html", topics=topics, sort=sort, sorts=TOPIC_SORTS,
                  allowed=[row[0].name for row in sorted(topics, key=lambda row: row[0].name.lower()) if not row[0].excluded])


@app.post("/topics/exclude")
def topic_exclude(request: Request, name: str = Form("", max_length=todos.TOPIC_MAX), excluded: str = Form("1"),
                  csrf: str = Form(""), back: str = Form("", max_length=20),
                  session: Session = Depends(get_session)):
    """Owner decision: no new tasks or notes for this topic (also for topics that do not exist yet)."""
    require_csrf(request, csrf)
    try:
        topic = todos.set_topic_excluded(session, name, excluded == "1")
    except todos.TodoError as exc:
        raise _todo_error(exc)
    return RedirectResponse(f"/topics/{topic.id}" if back == "topic" else "/topics", status_code=303)


@app.post("/topics/{topic_id}/rename")
def topic_rename(request: Request, topic_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], name: str = Form("", max_length=todos.TOPIC_MAX),
                 csrf: str = Form(""), session: Session = Depends(get_session), cfg: Config = Depends(get_config)):
    require_csrf(request, csrf)
    try:
        todos.rename_topic(session, topic_id, _redactor(session, cfg).text(name))
    except todos.TodoError as exc:
        if "no topic" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc))
        raise _todo_error(exc)
    return RedirectResponse(f"/topics/{topic_id}", status_code=303)


@app.get("/topics/{topic_id}/delete", response_class=HTMLResponse)
def topic_delete_confirm(request: Request, topic_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], session: Session = Depends(get_session),
                         cfg: Config = Depends(get_config)):
    found = topic_admin.topic_counts(session, topic_id)
    if found is None:
        raise HTTPException(status_code=404, detail="topic not found")
    topic, open_tasks, tasks, notes = found
    return render(request, cfg, "confirm_delete_topic.html", topic=topic, open_tasks=open_tasks, tasks=tasks,
                  notes=notes)


@app.post("/topics/delete")
def topic_delete(request: Request, topic_id: int = Form(..., ge=1, le=MAX_ID), expected_notes: int = Form(..., ge=0),
                 expected_tasks: int = Form(..., ge=0), exclude: str = Form(""),
                 csrf: str = Form(""), session: Session = Depends(get_session)):
    require_csrf(request, csrf)
    found = topic_admin.topic_counts(session, topic_id)
    if found is None:
        raise HTTPException(status_code=404, detail="topic not found")
    if (found[3], found[2]) != (expected_notes, expected_tasks):
        # Something was added since the owner looked at the page: nothing is deleted.
        raise HTTPException(status_code=409, detail=get_text("ui_changed_since", cfg_lang()))
    topic_admin.delete_topic(session, now_utc(), topic_id, keep_excluded=exclude == "1")
    return RedirectResponse("/topics", status_code=303)


@app.get("/topics/{topic_id}", response_class=HTMLResponse)
def topic_detail(request: Request, topic_id: Annotated[int, PathParam(ge=1, le=MAX_ID)], session: Session = Depends(get_session),
                 cfg: Config = Depends(get_config)):
    found = todos.topic_timeline_by_id(session, topic_id)
    if found is None:
        raise HTTPException(status_code=404, detail="topic not found")
    topic, entries = found
    rows, _ = todos.list_todos(session, now_utc(), status="open", topic=topic.name, limit=todos.LIST_LIMIT_MAX,
                               include_excluded=True)
    return render(request, cfg, "topic.html", topic=topic, entries=entries, rows=rows)


@app.get("/digests", response_class=HTMLResponse)
@app.get("/digests/{day}", response_class=HTMLResponse)
def digest_page(request: Request, day: str = "", session: Session = Depends(get_session),
                cfg: Config = Depends(get_config)):
    """One day's overview with links to the previous and next saved day; the latest by default."""
    recent = todos.list_digests(session, 14)
    if not day:
        digest = recent[0] if recent else None
    else:
        try:
            digest = todos.get_digest(session, day)
        except todos.TodoError:
            raise HTTPException(status_code=404, detail="overview not found")
        if digest is None:
            raise HTTPException(status_code=404, detail="overview not found")
    older, newer = todos.digest_neighbours(session, digest.day) if digest else (None, None)
    day_recordings = todos.recordings_of_day(session, digest.day) if digest else []
    versions = todos.digest_versions(session, digest.day) if digest else []
    return render(request, cfg, "digests.html", digest=digest, recent=recent, older=older, newer=newer,
                  day_recordings=day_recordings, versions=versions)
