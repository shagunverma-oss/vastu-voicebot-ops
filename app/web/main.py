"""The dashboard. Built for ops staff: plain words, one button per step.

  /                 Reports: start a report (call list), past reports
  /reports/{id}     the 3 steps: call list sent, Sarvam results, download report
  /scripts          call scripts per call type, versions and status
  /help             how to
  /call-lists       check a call list or a file from Vastu (the Phase 1 checks)
  /validate         results: errors, warnings, fixes, unmapped-header dropdowns
  /mapping          save a header mapping for this client template, re-check
  /fixed/{token}    download the file with fixes applied
  /client-file      check a client file (allocation, bounce, ...) and record it

There are no approve or launch buttons, and nothing here talks to Sarvam. Auth is stubbed: every
action is logged as user "operator" until Phase 4 adds real login.

Run:  uvicorn app.web.main:app --reload
"""
from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from pathlib import Path

import datetime as dt

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from app import analytics, campaigns, config, runs, scripts
from app.sarvam import client as sarvam
from app.db import models as m
from app.db.session import (ROOT, audit, get_sessionmaker, save_mapping, saved_mapping, session_scope,
                            sync_registry)
from app.validation.client_files import FILE_TYPES, validate_client_file
from app.validation.upload import validate_upload_file

STUB_USER, STUB_ROLE = "operator", "operator"
WORK = ROOT / "out" / "web"          # gitignored; real client data may land here
DRAFTS = ROOT / "out" / "uploads"
MAX_ISSUES_SHOWN = 500

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
from app.web.icons import icon  # noqa: E402
templates.env.globals["icon"] = icon
templates.env.globals["show_scripts"] = False      # Scripts page hidden from the menu for now (still at /scripts)
templates.env.globals["show_upload_files"] = False # "Upload files" (make the file by hand) hidden for now (still at /sarvam-file)


@asynccontextmanager
async def lifespan(_app):
    WORK.mkdir(parents=True, exist_ok=True)
    engine = get_sessionmaker().kw["bind"]
    if engine.url.get_backend_name() == "sqlite":
        m.Base.metadata.create_all(engine)       # Postgres uses alembic upgrade head
    with session_scope() as s:
        sync_registry(s)
    stop = _start_watcher()
    stop_a = _start_analytics()
    yield
    stop.set()
    stop_a.set()


def _start_watcher():
    """Every few minutes: move started campaigns on and build their reports."""
    import os
    import threading
    stop = threading.Event()
    if os.environ.get("VASTU_WATCH", "1") == "0" or sarvam.settings() is None:
        return stop

    def loop():
        while not stop.wait(WATCH_SECONDS):
            try:
                with session_scope() as s:
                    campaigns.watch_once(s)
            except Exception as e:          # never let the watcher die; the next round tries again
                print(f"campaign watcher: {type(e).__name__}: {e}"[:300])
    threading.Thread(target=loop, name="campaign-watcher", daemon=True).start()
    return stop


WATCH_SECONDS = 120
ANALYTICS_SECONDS = 60
_sync_lock = __import__("threading").Lock()


def _sync_analytics() -> dict:
    """One read-only copy of campaigns and call attempts. One at a time."""
    from app.sarvam.campaigns import SarvamCampaigns
    cfg = sarvam.settings()
    if cfg is None:
        raise runs.PlainError("The calling platform is not connected yet.")
    if not _sync_lock.acquire(blocking=False):
        return {"busy": True}
    try:
        with session_scope() as s:
            return analytics.sync(s, sarvam.SarvamReader(cfg), SarvamCampaigns(cfg))
    finally:
        _sync_lock.release()


def _start_analytics():
    """Every minute: copy new call attempts for the Analytics screen."""
    import os
    import threading
    stop = threading.Event()
    if os.environ.get("VASTU_WATCH", "1") == "0" or sarvam.settings() is None:
        return stop

    def loop():
        while True:
            try:
                _sync_analytics()
            except Exception as e:          # never let it die; the next round tries again
                print(f"analytics copy: {type(e).__name__}: {e}"[:300])
            if stop.wait(ANALYTICS_SECONDS):
                return
    threading.Thread(target=loop, name="analytics-copy", daemon=True).start()
    return stop

app = FastAPI(title="Vastu Voicebot Ops", lifespan=lifespan)


def _bots():
    return [(k, b.get("name") or b["stage_label"]) for k, b in config.bots()["bots"].items()]


def _drafts():
    return sorted(p.name for p in DRAFTS.glob("*.csv")) if DRAFTS.exists() else []


def _store(data: bytes, filename: str) -> str:
    token = hashlib.sha256(data).hexdigest()[:24]
    suffix = ".csv" if filename.lower().endswith(".csv") else ".xlsx"
    (WORK / f"{token}{suffix}").write_bytes(data)
    return token + suffix


def _stored(token: str) -> Path:
    path = WORK / Path(token).name
    if not path.exists():
        raise HTTPException(404, "file not found; upload it again")
    return path


def _render_validation(request: Request, token: str, bot: str, filename: str, mapping: dict | None = None):
    path = _stored(token)
    with session_scope() as s:
        from app.validation.common import read_table
        headers = list(read_table(path.read_bytes(), path.name).columns)
        if mapping is None:
            mapping = saved_mapping(s, bot, headers) or {}
        res = validate_upload_file(path, bot, mapping)
        fixed_path = WORK / f"{Path(token).stem}_{bot}_fixed.csv"
        res.frame.to_csv(fixed_path, index=False, encoding="utf-8")
        audit(s, STUB_USER, STUB_ROLE, "upload_validated", bot=bot, file=filename, rows=res.row_count,
              errors=res.error_count, warnings=res.warning_count, fixed=res.fixed_count)
    cohort_headers = [c["header"] for c in config.cohort(bot)["columns"]]
    unfilled = [h for h in cohort_headers if h not in mapping and h in res.missing_headers]
    return templates.TemplateResponse(request, "validation.html", {
        "nav": "lists", "bot": bot, "bot_label": config.bots()["bots"][bot]["stage_label"], "filename": filename,
        "token": token, "res": res, "issues": res.issues[:MAX_ISSUES_SHOWN],
        "more": max(0, len(res.issues) - MAX_ISSUES_SHOWN), "mapping": mapping, "unfilled": unfilled,
        "cohort_headers": cohort_headers, "fixed_name": fixed_path.name,
    })


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _date(text: str) -> dt.date:
    try:
        return dt.date.fromisoformat(text)
    except ValueError:
        raise runs.PlainError("Please pick the call date.")


def _show_dates(ds) -> str:
    return ", ".join(d.call_date.strftime("%d %b %Y") for d in ds) or "-"


# ---- Start calls (home): raw list -> call type -> settings -> Start -> report

def _home(request: Request, error: str = ""):
    with session_scope() as s:
        rows = list(s.scalars(select(m.CampaignRun).order_by(m.CampaignRun.id.desc()).limit(20)))
        recent = [{"c": c, "type": runs.call_type_name(c.bot)} for c in rows]
        return templates.TemplateResponse(request, "start.html", {
            "nav": "start", "error": error, "recent": recent, "step": "upload"})


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return _home(request)


@app.post("/start")
async def start_upload(request: Request, password: str = Form(""), file: UploadFile = File(...)):
    from app.validation.common import is_locked, read_table, unlock
    data = await file.read()
    day = campaigns.default_call_date()
    try:
        if is_locked(data):
            if not password:
                raise runs.PlainError("This file has a password. Type the password in the box and upload it again.")
            try:
                data = unlock(data, password)          # the password itself is never saved
            except ValueError:
                raise runs.PlainError("That password did not open the file. Please check it and try again.")
        try:
            df = read_table(data, file.filename or "list.csv")
        except Exception:
            raise runs.PlainError("This file could not be opened. Please upload a .csv or .xlsx file.")
        if df.empty:
            raise runs.PlainError("This file has no rows.")
        guess = campaigns.guess_call_type(df, file.filename or "", day)
        with session_scope() as s:
            src = runs.save_file(s, "call_list", file.filename or "list.csv", data, STUB_USER)
            audit(s, STUB_USER, STUB_ROLE, "start_list_uploaded", file=src.sha256[:12], guess=guess.bot, sure=guess.sure)
            fid = src.id
    except runs.PlainError as e:
        return _home(request, error=str(e))
    return RedirectResponse(f"/start/{fid}?date={day.isoformat()}", status_code=303)


def _agent_choices() -> list[dict]:
    """Every agent, with the call type it runs: one list to pick from."""
    out = []
    for bot, name in campaigns.call_types():
        for a in campaigns.agents(bot):
            v = f" · v{a['version']}" if a.get("version") else ""
            out.append({"value": f"{bot}::{a['app_id']}", "bot": bot, "app_id": a["app_id"],
                        "label": f"{a['name']}{v} ({name})"})
    return out


def _start_page(request: Request, file_id: int, day: dt.date, bot: str = "", agent: str = "", error: str = "",
                st: "campaigns.CampaignSettings | None" = None):
    from app.validation.common import read_table
    with session_scope() as s:
        src = s.get(m.StoredFile, file_id)
        if src is None or src.kind != "call_list":
            raise HTTPException(404, "list not found; upload it again")
        df = read_table(runs.file_path(src).read_bytes(), src.filename)
        guess = campaigns.guess_call_type(df, src.filename, day)
        types = dict(campaigns.call_types())
        picked = bot in types
        bot = bot if picked else (guess.bot if guess.sure else "")
        choices = _agent_choices()
        base = {"nav": "start", "error": error, "file_id": file_id, "filename": src.filename, "call_date": day,
                "guess": guess, "guess_name": types.get(guess.bot, guess.bot), "choices": choices, "picked": picked}
        if not bot:                                   # the data doesn't say: ask, don't guess
            return templates.TemplateResponse(request, "start.html", {**base, "step": "pick", "chosen": ""})
        st = st or campaigns.CampaignSettings.defaults(bot)
        if agent and campaigns.agent(bot, agent) and agent != st.agent_id:
            st.agent_id, st.agent_version = agent, campaigns.agent(bot, agent).get("version")
        ctx = _check_list(s, src, bot, day)
        ready = ctx["res"].ready if not ctx["res"].missing_headers else None
        r = campaigns.readiness(bot, st)
        last = s.scalar(select(m.CampaignRun).where(m.CampaignRun.source_file_id == file_id, m.CampaignRun.bot == bot,
                                                    m.CampaignRun.call_date == day).order_by(m.CampaignRun.id.desc()))
        ag = campaigns.agent(bot, st.agent_id)
        fs = campaigns.settings_file()
        return templates.TemplateResponse(request, "start.html", {
            **base, **ctx, "step": "check", "chosen": f"{bot}::{st.agent_id}", "agent": ag,
            "agents": campaigns.agents(bot), "ready_count": (len(ready) if ready is not None else 0), "rd": r, "st": st,
            "retries_text": (f"{st.retries} retr{'ies' if st.retries != 1 else 'y'} · every "
                             + "/".join([str(st.retry_gap_minutes)] * st.retries) + " min") if st.retries else "No retries",
            "numbers": fs["phone_numbers"], "default_name": campaigns._name(bot, r.mode, day, campaigns.now_ist()),
            "already": last if last and last.status != "failed" else None,
            "test_preview": (campaigns.cohort_frame(ready, r) if ready is not None and r.mode == "test" else None)})


@app.get("/start/{file_id}", response_class=HTMLResponse)
def start_check(request: Request, file_id: int, date: str = "", bot: str = "", pick: str = ""):
    try:
        day = _date(date)
    except runs.PlainError:
        day = campaigns.default_call_date()
    agent = ""
    if "::" in pick:
        bot, agent = pick.split("::", 1)
    try:
        return _start_page(request, file_id, day, bot, agent)
    except runs.PlainError as e:
        return _home(request, error=str(e))


@app.post("/start/{file_id}/match")
async def start_match(request: Request, file_id: int):
    form = await request.form()
    bot, day = str(form.get("bot", "")), str(form.get("call_date", ""))
    if bot not in dict(campaigns.call_types()):
        raise HTTPException(400, "unknown call type")
    from app.validation.common import read_table
    with session_scope() as s:
        src = s.get(m.StoredFile, file_id)
        if src is None:
            raise HTTPException(404)
        headers = list(read_table(runs.file_path(src).read_bytes(), src.filename).columns)
        new = {k[4:]: v for k, v in form.items() if k.startswith("map:") and v}
        save_mapping(s, bot, headers, {**(saved_mapping(s, bot, headers) or {}), **new},
                     user=STUB_USER, template_name=src.filename)
    return RedirectResponse(f"/start/{file_id}?date={day}&pick={bot}::{form.get('agent', '')}", status_code=303)


@app.post("/start/{file_id}/launch")
async def start_launch(request: Request, file_id: int):
    form = await request.form()
    bot = str(form.get("bot", ""))
    if bot not in dict(campaigns.call_types()):
        raise HTTPException(400, "unknown call type")
    try:
        day = _date(str(form.get("call_date", "")))
    except runs.PlainError as e:
        return _home(request, error=str(e))
    st = None
    try:
        st = campaigns.CampaignSettings.from_form(bot, form)
        with session_scope() as s:
            src = s.get(m.StoredFile, file_id)
            if src is None:
                raise HTTPException(404)
            ctx = _check_list(s, src, bot, day)          # check again: what is sent is what was checked
            if ctx["res"].missing_headers:
                raise runs.PlainError("Some columns are still missing. Match them first.")
            c = campaigns.launch(s, src, ctx["res"].ready, bot, day, st, STUB_USER,
                                 confirmed=form.get("confirm") == "yes")
            cid = c.id
    except runs.PlainError as e:
        return _start_page(request, file_id, day, bot, error=str(e), st=st)
    return RedirectResponse(f"/campaigns/{cid}", status_code=303)


@app.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
def campaign_view(request: Request, campaign_id: int):
    return _campaign_page(request, campaign_id)


@app.post("/campaigns/{campaign_id}/report-now")
def campaign_report_now(request: Request, campaign_id: int):
    try:
        with session_scope() as s:
            c = s.get(m.CampaignRun, campaign_id)
            if c is None:
                raise HTTPException(404, "campaign not found")
            campaigns.report_now(s, c, user=STUB_USER)
    except (runs.PlainError, sarvam.SarvamError) as e:
        return _campaign_page(request, campaign_id, error=str(e))
    return RedirectResponse(f"/campaigns/{campaign_id}", status_code=303)


def _campaign_page(request: Request, campaign_id: int, error: str = ""):
    with session_scope() as s:
        c = s.get(m.CampaignRun, campaign_id)
        if c is None:
            raise HTTPException(404, "campaign not found")
        run = s.get(m.ReportRun, c.report_run_id) if c.report_run_id else None
        st = campaigns.CampaignSettings(**c.settings)
        return templates.TemplateResponse(request, "campaign.html", {
            "nav": "start", "c": c, "type": runs.call_type_name(c.bot), "run": run, "st_words": st.in_words(),
            "agent": campaigns.agent(c.bot, c.app_id),
            "s": (run.summary if run else None) or None, "refresh": c.status in campaigns.ACTIVE and not error,
            "error": error})


# ---- Reports

def _reports_page(request: Request, error: str = "", bot: str = ""):
    with session_scope() as s:
        rows = [{"run": r, "dates": _show_dates(runs.days(s, r)), "loans": sum(d.loans for d in runs.days(s, r))}
                for r in runs.recent_runs(s)]
    return templates.TemplateResponse(request, "reports.html", {
        "nav": "reports", "error": error, "call_types": runs.call_types(), "bot": bot,
        "today": dt.date.today().isoformat(), "runs": rows})


@app.get("/reports", response_class=HTMLResponse)
def reports_list(request: Request):
    return _reports_page(request)


@app.post("/reports/new")
async def report_new(request: Request, bot: str = Form(""), call_date: str = Form(""), file: UploadFile = File(...)):
    data = await file.read()
    try:
        with session_scope() as s:
            run = runs.new_run(s, bot, STUB_USER)
            runs.add_call_list(s, run, file.filename or "call list.csv", data, _date(call_date), STUB_USER)
            run_id = run.id
    except runs.PlainError as e:
        return _reports_page(request, str(e), bot)
    return RedirectResponse(f"/reports/{run_id}", status_code=303)


def _report_page(request: Request, run_id: int, error: str = "", done: str = "", open_add: bool = False):
    with session_scope() as s:
        run = s.get(m.ReportRun, run_id)
        if run is None:
            raise HTTPException(404, "report not found")
        ds = runs.days(s, run)
        step, waiting = runs.next_step(s, run)
        ids = {i for d in ds for i in (d.call_list_file_id, d.results_file_id) if i}
        files = {i: s.get(m.StoredFile, i).filename for i in ids}
        report = s.get(m.StoredFile, run.report_file_id) if run.report_file_id else None
        script = s.get(m.Script, run.script_id) if run.script_id else scripts.live_script(s, run.bot)
        summ = run.summary or None
        best = sorted((summ or {}).get("best_codes", {}).items(), key=lambda kv: -kv[1])
        highlights = [(k, v) for k, v in best if k in ("Already Paid", "Will Pay Now")]
        return templates.TemplateResponse(request, "report.html", {
            "nav": "reports", "error": error, "done": done, "run": run, "days": ds, "dates": _show_dates(ds),
            "step": step, "waiting": waiting, "files": files, "report_name": report.filename if report else "",
            "s": summ, "best_codes": best, "highlights": highlights, "open_add": open_add,
            "pct": lambda a, b: f"{(100 * a / b):.0f}%" if b else "-",
            "script": script, "script_name": scripts.type_name(script.call_type) if script else "",
            "statuses": scripts.STATUSES, "sarvam_on": sarvam.settings() is not None,
            "next_date": ((ds[-1].call_date + dt.timedelta(days=1)) if ds else dt.date.today()).isoformat()})


@app.get("/reports/{run_id}", response_class=HTMLResponse)
def report_view(request: Request, run_id: int):
    return _report_page(request, run_id)


@app.post("/reports/{run_id}/call-list", response_class=HTMLResponse)
async def report_call_list(request: Request, run_id: int, call_date: str = Form(""), file: UploadFile = File(...)):
    data = await file.read()
    try:
        with session_scope() as s:
            run = s.get(m.ReportRun, run_id)
            if run is None:
                raise HTTPException(404, "report not found")
            runs.add_call_list(s, run, file.filename or "call list.csv", data, _date(call_date), STUB_USER)
    except runs.PlainError as e:
        return _report_page(request, run_id, error=str(e), open_add=True)
    return RedirectResponse(f"/reports/{run_id}", status_code=303)


@app.post("/reports/{run_id}/results", response_class=HTMLResponse)
async def report_results(request: Request, run_id: int, call_date: str = Form(""), file: UploadFile = File(...)):
    data = await file.read()
    try:
        with session_scope() as s:
            run = s.get(m.ReportRun, run_id)
            if run is None:
                raise HTTPException(404, "report not found")
            runs.add_results(s, run, _date(call_date), file.filename or "results.csv", data, STUB_USER)
    except runs.PlainError as e:
        return _report_page(request, run_id, error=str(e))
    return _report_page(request, run_id, done="Report ready. Click Download report.")


@app.post("/reports/{run_id}/results-from-sarvam", response_class=HTMLResponse)
def report_results_from_sarvam(request: Request, run_id: int, call_date: str = Form(...)):
    """Step 2 without a download: read the day's calls from Sarvam (read-only)."""
    cfg = sarvam.settings()
    if cfg is None:
        return _report_page(request, run_id, error="The calling platform is not connected yet. Upload the results file instead.")
    day = _date(call_date)
    try:
        with session_scope() as s:
            run = s.get(m.ReportRun, run_id)
            if run is None:
                raise HTTPException(404, "report not found")
            app_id = config.any_bot(run.bot)["agent_id"]
            items = sarvam.SarvamReader(cfg).day_attempts(app_id, day)
            if not items:
                raise runs.PlainError(f"There are no calls from {run.title} on {day:%d %b %Y} yet. "
                                      "Check the call date, or try again after the campaign has run.")
            data = sarvam.attempts_to_frame(items, app_id).to_csv(index=False).encode("utf-8")
            runs.add_results(s, run, day, f"Call results {day:%d %b %Y} (fetched).csv", data, STUB_USER)
            audit(s, STUB_USER, STUB_ROLE, "results_fetched_from_sarvam", run=run_id, day=day.isoformat(),
                  attempts=len(items))
    except (runs.PlainError, sarvam.SarvamError) as e:
        return _report_page(request, run_id, error=str(e))
    return _report_page(request, run_id, done="Report ready. Click Download report.")


@app.get("/reports/{run_id}/download")
def report_download(run_id: int):
    with session_scope() as s:
        run = s.get(m.ReportRun, run_id)
        if run is None or not run.report_file_id:
            raise HTTPException(404, "this report is not ready yet")
        f = s.get(m.StoredFile, run.report_file_id)
        audit(s, STUB_USER, STUB_ROLE, "report_downloaded", run=run_id, file=f.sha256[:12])
        try:
            path = runs.file_path(f)
        except runs.PlainError as e:
            raise HTTPException(404, str(e))
        return FileResponse(path, filename=f.filename, media_type=XLSX)


# ---- Scripts

def _scripts_page(request: Request, error: str = "", done: str = ""):
    with session_scope() as s:
        types = []
        for key, name, _bots_ in scripts.SCRIPT_TYPES:
            vs = scripts.versions(s, key)
            types.append({"key": key, "name": name, "latest": vs[0] if vs else None, "older": vs[1:],
                          "file_names": {v.id: s.get(m.StoredFile, v.file_id).filename for v in vs}})
        return templates.TemplateResponse(request, "scripts.html", {
            "nav": "scripts", "error": error, "done": done, "types": types, "statuses": scripts.STATUSES})


@app.get("/scripts", response_class=HTMLResponse)
def scripts_view(request: Request):
    return _scripts_page(request)


@app.post("/scripts/upload", response_class=HTMLResponse)
async def scripts_upload(request: Request, call_type: str = Form(""), note: str = Form(""),
                         file: UploadFile = File(...)):
    data = await file.read()
    try:
        with session_scope() as s:
            sc = scripts.upload(s, call_type, file.filename or "", data, note, STUB_USER)
            msg = f"{scripts.type_name(call_type)}: version {sc.version} uploaded as a draft."
    except runs.PlainError as e:
        return _scripts_page(request, error=str(e))
    return _scripts_page(request, done=msg)


@app.post("/scripts/{script_id}/status", response_class=HTMLResponse)
def scripts_status(request: Request, script_id: int, status: str = Form("")):
    try:
        with session_scope() as s:
            sc = scripts.set_status(s, script_id, status, STUB_USER)
            msg = f"{scripts.type_name(sc.call_type)} v{sc.version}: {scripts.STATUSES[status]}."
    except runs.PlainError as e:
        return _scripts_page(request, error=str(e))
    return _scripts_page(request, done=msg)


@app.get("/scripts/{script_id}/download")
def scripts_download(script_id: int):
    with session_scope() as s:
        sc = s.get(m.Script, script_id)
        if sc is None:
            raise HTTPException(404)
        f = s.get(m.StoredFile, sc.file_id)
        try:
            return FileResponse(runs.file_path(f), filename=f.filename)
        except runs.PlainError as e:
            raise HTTPException(404, str(e))


# ---- Analytics

@app.get("/analytics", response_class=HTMLResponse)
def analytics_view(request: Request):
    return templates.TemplateResponse(request, "analytics.html", {
        "nav": "analytics", "ranges": analytics.RANGES, "connected_on": sarvam.settings() is not None})


@app.get("/analytics/data")
def analytics_data(range: str = "today", agent: str = "", start: str = "", end: str = ""):
    with session_scope() as s:
        return JSONResponse(analytics.data(s, range, agent, start_day=start, end_day=end))


@app.post("/analytics/refresh")
def analytics_refresh():
    try:
        got = _sync_analytics()
    except Exception as e:
        return JSONResponse({"ok": False, "message": str(e)[:300]}, status_code=200)
    return JSONResponse({"ok": True, **got})


# ---- Help and Call Lists

@app.get("/help", response_class=HTMLResponse)
def help_view(request: Request):
    return templates.TemplateResponse(request, "help.html", {"nav": "help"})


@app.get("/call-lists")
def call_lists():
    return RedirectResponse("/sarvam-file", status_code=303)


@app.get("/checks", response_class=HTMLResponse)
def detailed_checks(request: Request):
    """The detailed Phase 1 checker (every issue, manual column mapping)."""
    return templates.TemplateResponse(request, "call_lists.html", {
        "nav": "lists", "bots": _bots(), "drafts": _drafts(), "file_types": FILE_TYPES})


# ---- Files for Sarvam (any layout in, the exact Sarvam layout out)

FRIENDLY = {"loan_no": "loan number", "name": "customer name", "phone": "customer's phone number",
            "emi_amount": "EMI amount", "due_date": "EMI due date", "language": "language", "state": "state",
            "autopay": "autopay type", "lender_name": "lender name", "loan_type": "loan type",
            "representation_date": "re-presentation date", "total_charges": "total charges",
            "waiver_amount": "waiver amount", "segment": "DPD bucket", "overdue_emis": "number of overdue EMIs",
            "total_overdue": "total overdue amount", "cycle_status": "presentation result",
            "message_stage": "message stage", "ptp_count_month": "promises this month",
            "last_ptp_dates": "earlier promise dates", "ptp_allowed": "whether a new promise is allowed",
            "ptp_max_date": "latest promise date allowed"}
FIX_WORDS = {"name": "names tidied", "money": "amounts", "phone": "phone numbers", "date_format": "dates", "language": "language names"}


def _sarvam_page(request: Request, **ctx):
    base = {"nav": "lists", "call_types": runs.call_types(), "today": dt.date.today().isoformat(),
            "file_types": FILE_TYPES, "res": None, "bot": ""}
    return templates.TemplateResponse(request, "sarvam_file.html", {**base, **ctx})


@app.get("/sarvam-file", response_class=HTMLResponse)
def sarvam_file_form(request: Request):
    return _sarvam_page(request)


def _check_list(s, src: "m.StoredFile", bot: str, call_date: dt.date) -> dict:
    """Match, fix and check a raw list; save the ready and left-out files. Used by
    the home screen and the Files for Sarvam page."""
    from app.validation.common import read_table
    from app.validation.upload import validate_upload_frame
    try:
        df = read_table(runs.file_path(src).read_bytes(), src.filename)
    except Exception:
        raise runs.PlainError("This file could not be opened. Please upload a .csv or .xlsx file.")
    if df.empty:
        raise runs.PlainError("This file has no rows.")
    df = df.astype(object).where(~df.isna(), "")
    from app.ledger import store
    res = validate_upload_frame(df, bot, saved_mapping(s, bot, list(df.columns)), call_date,
                                ledger=store.ptp_entries(s),
                                skip=lambda nos: store.skip_reasons(s, bot, call_date, nos))
    stem = Path(src.filename).stem
    ready_id = left_id = None
    if not res.missing_headers:
        ready = runs.save_file(s, "sarvam_file", f"{stem} - upload file.csv",
                               res.ready.to_csv(index=False).encode("utf-8"), STUB_USER)
        ready_id = ready.id
        if len(res.left_out):
            left = runs.save_file(s, "left_out", f"{stem} - left out.csv",
                                  res.left_out.to_csv(index=False).encode("utf-8-sig"), STUB_USER)
            left_id = left.id
    from collections import Counter
    kinds = Counter(i.code for i in res.issues if i.severity == "fixed")
    audit(s, STUB_USER, STUB_ROLE, "sarvam_file_made", bot=bot, file=src.sha256[:12], rows=res.row_count,
          ready=len(res.ready), left_out=len(res.left_out), missing=res.missing_headers, how=res.how)
    cols = config.cohort(bot)["columns"]
    return dict(
        res=res, bot=bot, bot_name=runs.call_type_name(bot), call_date=call_date, filename=src.filename,
        file_id=src.id, ready_id=ready_id, left_id=left_id, left=len(res.left_out),
        headers=[c["header"] for c in cols], friendly={c["header"]: FRIENDLY.get(c["source"], c["header"]) for c in cols},
        how_text=__import__("app.validation.automap", fromlist=["HOW"]).HOW,
        shared=sum(1 for i in res.issues if i.code == "duplicate_phone"),
        earlier=_earlier_counts(res),
        has_setup=(config.CONFIG_DIR / "sarvam_setup" / f"{bot}.json").exists(),
        fixed=sum(kinds.values()), fixed_kinds=", ".join(FIX_WORDS.get(k, k) for k in kinds),
        problems=[i for i in res.issues if i.severity == "error" and i.code != "earlier_call"])


def _make_sarvam_file(request: Request, s, src: "m.StoredFile", bot: str, call_date: dt.date):
    return _sarvam_page(request, **_check_list(s, src, bot, call_date))


def _earlier_counts(res) -> list[tuple[str, int]]:
    """'Already reached', 'Promised to pay', 'Do not call' -> how many loans."""
    from collections import Counter
    c = Counter(i.message.split(":")[0].split(" on ")[0].replace("Promised to pay", "Promised to pay (date still ahead)")
                for i in res.issues if i.code == "earlier_call")
    return c.most_common()


@app.post("/sarvam-file", response_class=HTMLResponse)
async def sarvam_file(request: Request, bot: str = Form(""), call_date: str = Form(""),
                      password: str = Form(""), file: UploadFile = File(...)):
    from app.validation.common import is_locked, unlock
    data = await file.read()
    try:
        if bot not in dict(runs.call_types()):
            raise runs.PlainError("Please pick which call this list is for.")
        if is_locked(data):
            if not password:
                raise runs.PlainError("This file has a password. Type the password in the box and upload it again.")
            try:
                data = unlock(data, password)          # the password itself is never saved
            except ValueError:
                raise runs.PlainError("That password did not open the file. Please check it and try again.")
        with session_scope() as s:
            src = runs.save_file(s, "call_list", file.filename or "list.csv", data, STUB_USER)
            return _make_sarvam_file(request, s, src, bot, _date(call_date))
    except runs.PlainError as e:
        return _sarvam_page(request, error=str(e), bot=bot)


@app.post("/sarvam-file/{file_id}/match", response_class=HTMLResponse)
async def sarvam_file_match(request: Request, file_id: int):
    form = await request.form()
    bot = str(form.get("bot", ""))
    if bot not in dict(runs.call_types()):
        raise HTTPException(400, "unknown call")
    try:
        with session_scope() as s:
            src = s.get(m.StoredFile, file_id)
            if src is None:
                raise HTTPException(404)
            from app.validation.common import read_table
            headers = list(read_table(runs.file_path(src).read_bytes(), src.filename).columns)
            new = {k[4:]: v for k, v in form.items() if k.startswith("map:") and v}
            merged = {**(saved_mapping(s, bot, headers) or {}), **new}
            save_mapping(s, bot, headers, merged, user=STUB_USER, template_name=src.filename)
            return _make_sarvam_file(request, s, src, bot, _date(str(form.get("call_date", ""))))
    except runs.PlainError as e:
        return _sarvam_page(request, error=str(e), bot=bot)


@app.get("/sarvam-file/setup/{bot}.json")
def sarvam_setup(bot: str):
    """The column setup Sarvam asks for ("Upload as .json"), as used on the live campaigns."""
    p = config.CONFIG_DIR / "sarvam_setup" / f"{bot}.json"
    if bot not in dict(runs.call_types()) or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=f"column setup - {runs.call_type_name(bot)}.json", media_type="application/json")


@app.get("/sarvam-file/{file_id}/download")
def sarvam_file_download(file_id: int):
    with session_scope() as s:
        f = s.get(m.StoredFile, file_id)
        if f is None or f.kind not in ("sarvam_file", "left_out"):
            raise HTTPException(404)
        audit(s, STUB_USER, STUB_ROLE, "sarvam_file_downloaded", file=f.sha256[:12], kind=f.kind)
        try:
            return FileResponse(runs.file_path(f), filename=f.filename, media_type="text/csv")
        except runs.PlainError as e:
            raise HTTPException(404, str(e))


@app.post("/validate", response_class=HTMLResponse)
async def validate(request: Request, bot: str = Form(...), file: UploadFile | None = File(None),
                   draft: str = Form("")):
    if bot not in config.bot_keys():
        raise HTTPException(400, "unknown bot")
    if draft:
        src = DRAFTS / Path(draft).name
        if not src.exists():
            raise HTTPException(404, "draft not found")
        data, filename = src.read_bytes(), src.name
    elif file is not None and file.filename:
        data, filename = await file.read(), file.filename
    else:
        raise HTTPException(400, "choose a file or a draft")
    try:
        token = _store(data, filename)
        return _render_validation(request, token, bot, filename)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/mapping", response_class=HTMLResponse)
async def mapping(request: Request):
    form = await request.form()
    token, bot, filename = form["token"], form["bot"], form["filename"]
    if bot not in config.bot_keys():
        raise HTTPException(400, "unknown bot")
    new = {k[4:]: v for k, v in form.items() if k.startswith("map:") and v}
    path = _stored(token)
    from app.validation.common import read_table
    headers = list(read_table(path.read_bytes(), path.name).columns)
    with session_scope() as s:
        merged = {**(saved_mapping(s, bot, headers) or {}), **new}
        save_mapping(s, bot, headers, merged, user=STUB_USER, template_name=str(form.get("template_name") or ""))
    return _render_validation(request, token, bot, filename, merged)


@app.get("/fixed/{name}")
def fixed(name: str):
    path = WORK / Path(name).name
    if not path.exists() or not path.name.endswith("_fixed.csv"):
        raise HTTPException(404)
    return FileResponse(path, filename=path.name, media_type="text/csv")


@app.post("/client-file", response_class=HTMLResponse)
async def client_file(request: Request, file_type: str = Form(...), month: str = Form(...),
                      file: UploadFile = File(...)):
    if file_type not in FILE_TYPES:
        raise HTTPException(400, "unknown file type")
    data = await file.read()
    try:
        res = validate_client_file(data, file_type, filename=file.filename)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with session_scope() as s:
        s.add(m.ClientFileRecord(file_type=file_type, month=month, filename=file.filename, sha256=res.sha256,
                                 row_count=res.row_count, error_count=sum(i.severity == "error" for i in res.issues),
                                 header_map=res.header_map, received_by=STUB_USER))
        audit(s, STUB_USER, STUB_ROLE, "client_file_checked", file_type=file_type, month=month,
              file=file.filename, rows=res.row_count, ok=res.ok)
    status = config.client_files()["file_types"][file_type]["status"]
    return templates.TemplateResponse(request, "client_file.html", {
        "nav": "lists", "res": res, "filename": file.filename, "month": month, "status": status,
        "issues": res.issues[:MAX_ISSUES_SHOWN], "more": max(0, len(res.issues) - MAX_ISSUES_SHOWN)})
