"""The home-screen flow: raw list from Vastu -> campaign in Sarvam -> report.

1. guess the call type from the raw file (detect), the person confirms or changes it
2. the list is matched and checked as on the Files for Sarvam page (main.py)
3. campaign settings: defaults from config/campaigns.yaml, the person may change them
4. launch(): only after "I have checked this" + Start. TEST mode until a call type
   is signed off: test agent, team numbers only, never in the ledger
5. watch_once(): runs every few minutes; when the campaign is over it waits for
   Sarvam's after-call analysis, reads the results and builds the report.
"""
from __future__ import annotations

import datetime as dt
import io
import os
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Optional

import pandas as pd
import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import config, runs
from app.db import models as m
from app.db.session import audit
from app.sarvam import client as sv
from app.sarvam.campaigns import SarvamCampaigns

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ACTIVE = ("starting", "scheduled", "calling", "finishing")


@lru_cache(maxsize=1)
def settings_file() -> dict:
    return yaml.safe_load((config.CONFIG_DIR / "campaigns.yaml").read_text(encoding="utf-8"))


def call_types() -> list[tuple[str, str]]:
    """Call types that can be started from the home screen."""
    return [(k, runs.call_type_name(k)) for k in settings_file()["call_types"]]


def agents(bot: str) -> list[dict]:
    """The agents that can run this call type; the first is the default."""
    return list((settings_file()["call_types"].get(bot) or {}).get("agents") or [])


def agent(bot: str, app_id: str) -> dict:
    return next((a for a in agents(bot) if a["app_id"] == app_id), {})


def default_call_date(now: Optional[dt.datetime] = None, end_time: str = "19:00") -> dt.date:
    """Today, or tomorrow once today's calling hours are nearly over."""
    now = now or now_ist()
    close = dt.datetime.combine(now.date(), dt.time.fromisoformat(end_time))
    return now.date() if now < close - dt.timedelta(minutes=30) else now.date() + dt.timedelta(days=1)


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST).replace(tzinfo=None)


# ---------------------------------------------------------------- 1. guess the call type

@dataclass
class Guess:
    bot: str
    reasons: list[str]          # plain words: why we think so
    sure: bool                  # False: two call types looked equally likely


def _letters(t) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(t).lower()).strip()


def _due_dates(df: pd.DataFrame) -> pd.Series:
    cols = [c for c in df.columns if "due" in _letters(c)]
    for c in cols:
        v = df[c].astype(str).str.strip()
        iso = v.str.match(r"^\d{4}-\d{2}-\d{2}").mean() > 0.5          # 2026-12-05: year first, never day first
        d = pd.to_datetime(v, errors="coerce", dayfirst=not iso, format="mixed")
        if d.notna().mean() > 0.5:
            return d.dropna()
    return pd.Series(dtype="datetime64[ns]")


def guess_call_type(df: pd.DataFrame, filename: str, call_date: dt.date) -> Guess:
    rules = settings_file()["detect"]
    name, headers = _letters(filename), {_letters(c) for c in df.columns}
    due = _due_dates(df)
    median = due.median().date() if len(due) else None
    score, why = {k: 0 for k in rules}, {k: [] for k in rules}
    for bot, r in rules.items():
        w = next((w for w in r["name_words"] if _letters(w) in name), None)
        if w:
            score[bot] += 3
            why[bot].append(f"the file name has \"{w}\"")
        cols = [c for c in r["columns"] if _letters(c) in headers]
        if cols:
            score[bot] += 2
            why[bot].append("it has the column" + ("s " if len(cols) > 1 else " ") + ", ".join(f"\"{c.title()}\"" for c in cols[:3]))
        if median:
            if r["due"] == "past" and median <= call_date:
                score[bot] += 2
                why[bot].append(f"the due dates ({median:%d %b}) are on or before the call date, so the EMI is already due")
            if r["due"] == "future" and median > call_date:
                score[bot] += 2
                why[bot].append(f"the due dates ({median:%d %b}) are after the call date, so the EMI is still to come")
    ranked = sorted(score, key=lambda k: -score[k])
    best = ranked[0]
    sure = score[best] > 0 and (len(ranked) == 1 or score[best] > score[ranked[1]])
    return Guess(best, why[best] or ["nothing in the file clearly says, so please check"], sure)


# ---------------------------------------------------------------- 3. settings

@dataclass
class CampaignSettings:
    retries: int
    retry_gap_minutes: int
    retry_short_calls: bool
    short_call_seconds: int
    start_time: str
    end_time: str
    calls_per_second: float
    agent_id: str = ""
    agent_version: Optional[int] = None
    name: str = ""                       # blank: made from the call type and date

    @classmethod
    def defaults(cls, bot: str) -> "CampaignSettings":
        first = agents(bot)[0] if agents(bot) else {}
        return cls(**settings_file()["call_types"][bot]["defaults"], agent_id=first.get("app_id", ""),
                   agent_version=first.get("version"))

    @classmethod
    def from_form(cls, bot: str, form) -> "CampaignSettings":
        d = asdict(cls.defaults(bot))
        try:
            for k in ("retries", "retry_gap_minutes", "short_call_seconds"):
                if str(form.get(k, "")).strip():
                    d[k] = int(str(form.get(k)).strip())
            if str(form.get("calls_per_second", "")).strip():
                d["calls_per_second"] = float(str(form.get("calls_per_second")).strip())
        except ValueError:
            raise runs.PlainError("Please type whole numbers in the campaign settings.")
        if "start_time" in form:
            d["start_time"] = str(form.get("start_time")).strip()[:5]
            d["end_time"] = str(form.get("end_time")).strip()[:5]
            d["retry_short_calls"] = str(form.get("retry_short_calls", "")) in ("on", "true", "1", "yes")
        if str(form.get("agent", "")).strip():
            d["agent_id"] = str(form.get("agent")).strip()
            if d["agent_id"] not in {a["app_id"] for a in agents(bot)}:
                raise runs.PlainError("Please pick an agent from the list.")
            v = str(form.get("agent_version", "")).strip()
            if v:
                if not v.isdigit() or int(v) < 1:
                    raise runs.PlainError("The agent version is a whole number, like 1 or 17.")
                d["agent_version"] = int(v)
            else:
                d["agent_version"] = agent(bot, d["agent_id"]).get("version")
        if str(form.get("name", "")).strip():
            d["name"] = re.sub(r"[^A-Za-z0-9 _-]", "", str(form.get("name")))[:50].strip()
        s = cls(**d)
        s.check()
        return s

    def check(self) -> None:
        def hm(t):
            if not re.fullmatch(r"\d\d:\d\d", t):
                raise runs.PlainError("Please give the calling hours like 09:00 and 18:00.")
            return dt.time.fromisoformat(t)
        if not 0 <= self.retries <= 5:
            raise runs.PlainError("Retries can be from 0 to 5.")
        if not 30 <= self.retry_gap_minutes <= 600:
            raise runs.PlainError("The gap between tries can be from 30 to 600 minutes.")
        if not 10 <= self.short_call_seconds <= 120:
            raise runs.PlainError("A short call can be from 10 to 120 seconds.")
        if not 0.5 <= self.calls_per_second <= 5:
            raise runs.PlainError("Calls per second can be from 0.5 to 5.")
        a, b = hm(self.start_time), hm(self.end_time)
        if a < dt.time(8) or b > dt.time(19) or a >= b:   # RBI: 8 am to 7 pm
            raise runs.PlainError("Calling hours must be between 08:00 and 19:00 (RBI rule), and start before they end.")

    def retry_config(self) -> dict:
        errors = {"provider_error": {"enabled": True, "max_retries": 3, "retry_interval_minutes": 5},
                  "internal_error": {"enabled": True, "max_retries": 3, "retry_interval_minutes": 5}}
        if not self.retries:
            return {"max_retries": 0, "retry_interval_minutes": [], "retry_on": errors}
        on = {"busy": {"enabled": True}, "failed": {"enabled": True}, "no_answer": {"enabled": True},
              "short_duration": ({"enabled": True, "threshold_seconds": self.short_call_seconds}
                                 if self.retry_short_calls else None)}
        return {"max_retries": self.retries, "retry_interval_minutes": [self.retry_gap_minutes] * self.retries,
                "retry_on": {**on, **errors}}

    def in_words(self) -> list[str]:
        out = [f"Calling hours {self.start_time} to {self.end_time}"]
        if self.retries:
            out.append(f"If not answered, busy or failed: try again {self.retries} more time"
                       f"{'s' if self.retries > 1 else ''}, {self.retry_gap_minutes} minutes apart")
            if self.retry_short_calls:
                out.append(f"Calls shorter than {self.short_call_seconds} seconds are also tried again")
        else:
            out.append("One try per customer, no retries")
        out.append(f"{self.calls_per_second:g} calls per second")
        return out


# ---------------------------------------------------------------- 4. start

def test_numbers() -> list[str]:
    """Team phone numbers for test campaigns: VASTU_TEST_NUMBERS in the environment or .env."""
    raw = os.environ.get("VASTU_TEST_NUMBERS") or sv._env_file().get("VASTU_TEST_NUMBERS", "")
    out = []
    for part in re.split(r"[,;\n]+", raw):           # spaces inside a number are fine: +91 90000 00002
        d = re.sub(r"\D", "", part)
        if len(d) == 12 and d.startswith("91"):
            d = d[2:]
        if len(d) == 10 and d[0] in "6789":
            out.append("+91" + d)
    return list(dict.fromkeys(out))[: settings_file()["max_test_numbers"]]


@dataclass
class Readiness:
    mode: str                     # test / live
    app_id: str
    version: Optional[int]
    problems: list[str]           # plain words; Start is off while any is listed
    numbers: list[str]            # test mode: who will be called


def readiness(bot: str, st: Optional["CampaignSettings"] = None) -> Readiness:
    ct = settings_file()["call_types"].get(bot)
    if ct is None:
        return Readiness("test", "", None, ["This call type can't be started from the dashboard yet."], [])
    st = st or CampaignSettings.defaults(bot)
    live = bool(ct.get("live_signed_off"))
    problems = []
    if sv.settings() is None:
        problems.append("The calling platform is not connected (no API key in the settings). Ask Resollect.")
    if not st.agent_id or not agent(bot, st.agent_id):
        problems.append(f"No agent is set up for {runs.call_type_name(bot)} yet. Ask Resollect.")
    nums = [] if live else test_numbers()
    if not live and not nums:
        problems.append("No team numbers are set for test calls (VASTU_TEST_NUMBERS). Ask Resollect.")
    if not (config.CONFIG_DIR / "sarvam_setup" / f"{bot}.json").exists():
        problems.append("The column setup for this call type is missing. Ask Resollect.")
    return Readiness("live" if live else "test", st.agent_id, st.agent_version, problems, nums)


def cohort_frame(ready: pd.DataFrame, r: Readiness) -> pd.DataFrame:
    """Exactly the rows that will be called. Test: the first few customers' details, team numbers."""
    if r.mode == "live":
        return ready
    test = ready.head(len(r.numbers)).copy()
    test["Customer contact no."] = [n[-10:] for n in r.numbers[: len(test)]]
    return test


def _hours(day: dt.date, s: CampaignSettings) -> tuple[dt.datetime, dt.datetime]:
    return (dt.datetime.combine(day, dt.time.fromisoformat(s.start_time)),
            dt.datetime.combine(day, dt.time.fromisoformat(s.end_time)))


def _utc(t: dt.datetime) -> str:
    return t.replace(tzinfo=IST).astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _name(bot: str, mode: str, day: dt.date, now: dt.datetime) -> str:
    short = {"legacy_bucketx": "Bucket X", "legacy_predue": "Pre-Due"}.get(bot) or runs.call_type_name(bot)
    n = f"{'TEST ' if mode == 'test' else ''}Vastu {short} {day:%d %b} {now:%H%M}"
    return re.sub(r"[^A-Za-z0-9 _-]", "", n)[:50]


def launch(s: Session, source: m.StoredFile, ready: pd.DataFrame, bot: str, call_date: dt.date,
           st: CampaignSettings, user: str, confirmed: bool,
           writer: Optional[SarvamCampaigns] = None, now: Optional[dt.datetime] = None,
           sleep=None) -> m.CampaignRun:
    """Start one campaign. Only ever called from the Start button."""
    import time as _time
    sleep = sleep or _time.sleep
    if not confirmed:
        raise runs.PlainError("Please tick \"I have checked this\" before starting.")
    r = readiness(bot, st)
    if not r.problems and not st.agent_version:
        r.problems.append("Type the agent's committed version under Change settings, then press Start.")
    if r.problems:
        raise runs.PlainError(" ".join(r.problems))
    st.check()
    now = now or now_ist()
    if call_date < now.date():
        raise runs.PlainError("The call date has passed. Pick today or a later date.")
    open_hour, close_hour = _hours(call_date, st)
    fs = settings_file()
    start = max(now + dt.timedelta(minutes=fs["start_delay_minutes"]), open_hour)
    if start >= close_hour - dt.timedelta(minutes=15):
        raise runs.PlainError(f"Calling hours on {call_date:%d %b} end at {st.end_time}; it's too late to start. "
                              "Pick tomorrow's date, or change the calling hours.")
    already = s.scalar(select(m.CampaignRun).where(
        m.CampaignRun.source_file_id == source.id, m.CampaignRun.bot == bot, m.CampaignRun.call_date == call_date,
        m.CampaignRun.mode == r.mode, m.CampaignRun.status.in_(ACTIVE + ("report_ready",))))
    if already:
        raise runs.PlainError(f"This list was already started for {call_date:%d %b} (campaign {already.id}). "
                              "See it on the home screen.")
    cohort = cohort_frame(ready, r)
    if r.mode == "test":                       # belt and braces: a test campaign calls only team numbers
        allowed = {n[-10:] for n in r.numbers}
        if not set(cohort["Customer contact no."].astype(str)) <= allowed:
            raise runs.PlainError("Stopped: a test campaign may only call the team's numbers.")
    if cohort.empty:
        raise runs.PlainError("There is nobody to call in this list.")
    csv_bytes = cohort.to_csv(index=False).encode("utf-8")
    cname = st.name or _name(bot, r.mode, call_date, now)
    if r.mode == "test" and not cname.upper().startswith("TEST"):
        cname = ("TEST " + cname)[:50]
    cf = runs.save_file(s, "campaign_list", f"{cname}.csv", csv_bytes, user)
    c = m.CampaignRun(bot=bot, call_date=call_date, mode=r.mode, source_file_id=source.id, cohort_file_id=cf.id,
                   customers=len(cohort), app_id=r.app_id, app_version=int(r.version), settings=asdict(st),
                   name=cname, status="starting", start_at=start, end_at=close_hour,
                   created_at=now, created_by=user, message="Setting up the campaign...")  # IST, like start/end
    s.add(c)
    s.flush()
    audit(s, user, "operator", "campaign_start_pressed", campaign=c.id, bot=bot, mode=r.mode, customers=len(cohort),
          app_id=r.app_id, version=r.version, settings=asdict(st), call_date=call_date.isoformat())
    writer = writer or SarvamCampaigns(sv.settings())
    body = {"name": c.name, "description": f"Started from the Vastu dashboard ({r.mode}) by {user}"[:150],
            "app_config": {"app_id": r.app_id, "app_version": int(r.version), "app_type": "agent",
                           "attempts_per_second": st.calls_per_second,
                           "connection_configs": [{"connection_id": fs["connection_id"],
                                                   "phone_numbers": fs["phone_numbers"], "weight": 1}],
                           "retry_config": st.retry_config(), "phone_rotation": {"agent": False}},
            "start_timestamp": _utc(start), "end_timestamp": _utc(close_hour),
            "allowed_schedule": {"timezone": fs["timezone"], "allowed_start_time": st.start_time,
                                 "allowed_end_time": st.end_time, "allowed_days": fs["days"]}}
    try:
        made = writer.create(body)
    except sv.SarvamError as e:
        c.status, c.message = "failed", f"Not started. {e}"
        audit(s, user, "operator", "campaign_failed", campaign=c.id, step="create", error=str(e))
        return c
    c.sarvam_campaign_id, c.sarvam_status = made.get("campaign_id"), made.get("status")
    audit(s, user, "operator", "campaign_created", campaign=c.id, sarvam_campaign=c.sarvam_campaign_id)
    problem = None
    try:
        setup = (config.CONFIG_DIR / "sarvam_setup" / f"{bot}.json").read_bytes()
        co = writer.upload_cohort(c.sarvam_campaign_id, c.name[:50], csv_bytes, setup)
        c.sarvam_cohort_id = co.get("cohort_id")
        deadline = _time.monotonic() + 150
        while co.get("status") == "processing" and _time.monotonic() < deadline:
            sleep(5)
            co = writer.cohort(c.sarvam_campaign_id, c.sarvam_cohort_id)
        res = co.get("result") or {}
        if co.get("status") != "completed":
            problem = f"The calling platform did not finish reading the list (status: {co.get('status')})."
        elif int(res.get("valid_records") or 0) != len(cohort) or int(res.get("rejected_records") or 0):
            problem = (f"The calling platform accepted {res.get('valid_records', 0)} of {len(cohort)} customers "
                       f"and turned down {res.get('rejected_records', 0)}.")
    except sv.SarvamError as e:
        problem = str(e)
    if problem:
        try:
            writer.cancel(c.sarvam_campaign_id)
            c.message = f"Not started: {problem} The campaign was cancelled, so nobody is called."
        except sv.SarvamError as e:
            c.message = (f"Not started: {problem} The dashboard could NOT cancel it ({e}). "
                         f"Cancel campaign \"{c.name}\" on the calling platform now (ask Resollect).")
        c.status = "failed"
        audit(s, user, "operator", "campaign_failed", campaign=c.id, step="cohort", error=problem)
        return c
    c.status = "scheduled"
    c.message = f"Calls start at {start:%H:%M} on {start:%d %b}."
    c.updated_at = now_ist()
    audit(s, user, "operator", "campaign_scheduled", campaign=c.id, sarvam_campaign=c.sarvam_campaign_id,
          cohort=c.sarvam_cohort_id, customers=len(cohort))
    return c


# ---------------------------------------------------------------- 5. watch and report

def _build_report(s: Session, c: m.CampaignRun, reader: sv.SarvamReader, user: str) -> None:
    items = reader.day_attempts(c.app_id, c.call_date, campaign_id=c.sarvam_campaign_id)
    run = runs.new_run(s, c.bot, user, is_test=(c.mode == "test"))
    cf = s.get(m.StoredFile, c.cohort_file_id)
    runs.add_call_list(s, run, cf.filename, runs.file_path(cf).read_bytes(), c.call_date, user)
    frame = sv.attempts_to_frame(items, c.app_id)
    if frame.empty:
        c.report_run_id, c.status = run.id, "report_ready"
        c.message = "No calls were made in this campaign."
        return
    runs.add_results(s, run, c.call_date, f"Call results {c.call_date:%d %b %Y} - {c.name}.csv",
                     frame.to_csv(index=False).encode("utf-8"), user, expected_app=c.app_id)
    c.report_run_id, c.status = run.id, "report_ready"
    c.message = f"Report ready: {len(frame):,} calls."


def report_now(s: Session, c: m.CampaignRun, reader: Optional[sv.SarvamReader] = None,
               writer: Optional[SarvamCampaigns] = None, now: Optional[dt.datetime] = None,
               user: str = "dashboard") -> None:
    """Build the report at once instead of waiting for the usual results wait.

    Only once the calls are over (ended or cancelled on the calling platform): a report made while the
    campaign is still calling would miss the calls still to come."""
    if c.status == "report_ready":
        raise runs.PlainError("The report is already ready.")
    if c.status not in ("scheduled", "calling", "finishing"):
        raise runs.PlainError("This campaign has no calls to report on.")
    cfg = sv.settings()
    if cfg is None:
        raise runs.PlainError("The calling platform is not connected. Ask Resollect to add the API key.")
    now = now or now_ist()
    reader = reader or sv.SarvamReader(cfg)
    writer = writer or SarvamCampaigns(cfg)
    if c.status != "finishing":
        st = writer.campaign(c.sarvam_campaign_id).get("status")
        c.sarvam_status = st
        if st not in ("ended", "cancelled") and now < c.end_at:
            raise runs.PlainError("The calls are still going. Stop the campaign on the calling platform first, "
                                  "or wait until it ends.")
    c.status, c.results_at = "finishing", now
    _build_report(s, c, reader, user)
    c.updated_at = now
    audit(s, user, "system", "campaign_report_built_early", campaign=c.id, run=c.report_run_id)


def watch_once(s: Session, reader: Optional[sv.SarvamReader] = None, writer: Optional[SarvamCampaigns] = None,
               now: Optional[dt.datetime] = None, user: str = "dashboard") -> int:
    """Move every running campaign one step on. Returns how many were looked at."""
    cfg = sv.settings()
    if cfg is None:
        return 0
    now = now or now_ist()
    reader = reader or sv.SarvamReader(cfg)
    writer = writer or SarvamCampaigns(cfg)
    wait = dt.timedelta(minutes=settings_file()["results_wait_minutes"])
    todo = list(s.scalars(select(m.CampaignRun).where(m.CampaignRun.status.in_(("scheduled", "calling", "finishing")))))
    for c in todo:
        try:
            if c.status in ("scheduled", "calling"):
                st = writer.campaign(c.sarvam_campaign_id).get("status")
                c.sarvam_status = st
                if st in ("ended", "cancelled") or now >= c.end_at:
                    c.status, c.results_at = "finishing", now + wait
                    c.message = f"Calls are over. The report comes at about {c.results_at:%H:%M}."
                elif st in ("active", "paused"):
                    c.status = "calling"
                    c.message = "Calling now." if st == "active" else "Paused."
            if c.status == "finishing" and now >= c.results_at:
                _build_report(s, c, reader, user)
                audit(s, user, "system", "campaign_report_built", campaign=c.id, run=c.report_run_id)
        except (sv.SarvamError, runs.PlainError) as e:
            c.message = f"Waiting: {e} The dashboard tries again in a few minutes."
        c.updated_at = now
    return len(todo)
