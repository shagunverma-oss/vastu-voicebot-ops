"""Analytics screen: live numbers from the calling platform.

The platform's analytics API answers one agent at a time and pages 1,000 calls
at a time, too slow to ask on every screen refresh. So a background loop
copies the call attempts into our own table (`sync`), and the screen reads
that table (`data`) every 30 seconds.

`sync` only reads from the platform. Each round:
  1. lists every campaign (names, agent, status: running / ended ...);
  2. for each agent with a campaign, copies the attempts since it last looked,
     going back an hour more each time, because the after-call analysis
     (result, promise) can arrive up to 15 minutes after the call.
Agents whose campaigns all ended more than a day before the last copy are
left alone, so a quiet day costs one request a minute.
"""
from __future__ import annotations

import datetime as dt
from collections import Counter
from typing import Optional

from sqlalchemy import func, select

from app.campaigns import IST, now_ist, settings_file
from app.db import models as m
from app.dispositions import label
from app.ingest.exports import PROMISE_CODES, parse_time

BACKFILL_DAYS = 30            # the first copy of an agent goes back this far
OVERLAP = dt.timedelta(hours=1)
LIVE_WINDOW = dt.timedelta(minutes=15)
DONE = {"ended", "completed", "cancelled", "canceled", "failed"}
RANGES = {"today": "Today", "7d": "Last 7 days", "30d": "Last 30 days"}
NC = {"no_answer": "No answer", "busy": "Busy", "failed": "Call failed"}


# ---------------------------------------------------------------- copying

def _ist(v) -> Optional[dt.datetime]:
    if not v:
        return None
    s = str(v)
    return parse_time(s if s.endswith("Z") or "+" in s[10:] else s + "Z")   # the API sends UTC


def _attempt_row(a: dict, app_id: str) -> Optional[dict]:
    if int(a.get("is_debug_call") or 0) == 1:
        return None
    status = str(a.get("connectivity_status") or "").strip().lower()
    if not status:                                       # never dialled (queued retry when the campaign ended)
        return None
    status = "connected" if status in ("connected", "answered") else status
    started = _ist(a.get("start_datetime") or a.get("attempted_at"))
    if started is None:
        return None
    av = a.get("agent_variables") or {}
    return {"attempt_id": str(a.get("attempt_id")), "app_id": app_id, "campaign_id": str(a.get("campaign_id") or ""),
            "started_at": started, "status": status,
            "disposition": (str(av.get("disposition") or "na").strip()[:48] if status == "connected" else ""),
            "duration": float(a.get("duration_in_seconds") or 0),
            "loan_no": str(av.get("loan_account_number") or "").strip()[:64]}


def _save_attempts(s, rows: list[dict]) -> int:
    rows = [r for r in rows if r]
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        have = {a.attempt_id: a for a in s.scalars(select(m.CallAttempt).where(
            m.CallAttempt.attempt_id.in_([r["attempt_id"] for r in chunk])))}
        for r in chunk:
            a = have.get(r["attempt_id"])
            if a is None:
                s.add(m.CallAttempt(**r))
            else:
                for k, v in r.items():
                    setattr(a, k, v)
        s.flush()
    return len(rows)


def sync(s, reader, writer, now: Optional[dt.datetime] = None) -> dict:
    """One round of copying. Read-only towards the platform. Returns counts."""
    now = now or now_ist()
    camps = writer.all_campaigns()
    by_app: dict[str, list[m.PlatformCampaign]] = {}
    for c in camps:
        cid = c.get("campaign_id")
        if not cid:
            continue
        row = s.get(m.PlatformCampaign, cid) or m.PlatformCampaign(campaign_id=cid)
        row.name = str(c.get("name") or cid)[:200]
        row.app_id = str(c.get("app_id") or "")
        row.status = str(c.get("status") or "").lower()[:24]
        row.start_at = _ist(c.get("start_timestamp"))
        row.seen_at = now
        s.add(row)
        by_app.setdefault(row.app_id, []).append(row)
    s.commit()                                           # saved per step: the screen fills as it goes

    copied = 0
    for app_id, cs in by_app.items():
        if not app_id:
            continue
        mark = s.get(m.AnalyticsSync, app_id)
        latest = max((c.start_at for c in cs if c.start_at), default=None)
        active = any(c.status not in DONE for c in cs)
        if mark and not active and latest and mark.synced_until > latest + dt.timedelta(days=1):
            mark.synced_until = now                      # checked: nothing new can arrive
            s.commit()
            continue
        since = (mark.synced_until - OVERLAP) if mark else now - dt.timedelta(days=BACKFILL_DAYS)
        start = since
        filters = [{"field": "is_debug_call", "operator": "equals", "value": "false"}]
        while start < now:                               # a day at a time keeps each request small
            end = min(start + dt.timedelta(days=1), now)
            items = reader.attempts(app_id, start.replace(tzinfo=IST), end.replace(tzinfo=IST), filters=filters)
            copied += _save_attempts(s, [_attempt_row(a, app_id) for a in items])
            start = end
            if mark is not None:
                mark.synced_until = end
            s.commit()
        if mark is None:
            mark = m.AnalyticsSync(app_id=app_id, synced_until=now)
            s.add(mark)
        mark.synced_until = now
        s.commit()
    return {"campaigns": len(camps), "attempts": copied}


def last_sync(s) -> Optional[dt.datetime]:
    return s.scalar(select(func.max(m.AnalyticsSync.synced_until)))


# ---------------------------------------------------------------- reading

def agent_names() -> dict[str, str]:
    cfg = settings_file()
    names = dict(cfg.get("agent_names") or {})
    for ct in cfg["call_types"].values():
        for a in ct.get("agents") or []:
            names.setdefault(a["app_id"], a["name"])
    return names


def _bot_of(app_id: str) -> Optional[str]:
    for bot, ct in settings_file()["call_types"].items():
        if any(a["app_id"] == app_id for a in ct.get("agents") or []):
            return bot
    return None


def _start(rng: str, now: dt.datetime) -> dt.datetime:
    today = dt.datetime.combine(now.date(), dt.time(0, 0))
    return {"today": today, "7d": today - dt.timedelta(days=6), "30d": today - dt.timedelta(days=29)}.get(rng, today)


def _pct(a: int, b: int) -> float:
    return round(100 * a / b, 1) if b else 0.0


def _day(v) -> Optional[dt.date]:
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v or "").strip())
    except ValueError:
        return None


def _span(rng: str, now: dt.datetime, start_day=None, end_day=None):
    """The time window to count: a preset range, or the days picked on screen (both ends included)."""
    a, b = _day(start_day), _day(end_day)
    if a or b:
        a, b = a or b, b or a
        if a > b:
            a, b = b, a
        name = a.strftime("%d %b %Y") if a == b else f"{a.strftime('%d %b')} to {b.strftime('%d %b %Y')}"
        return "custom", name, dt.datetime.combine(a, dt.time(0)), dt.datetime.combine(b + dt.timedelta(days=1), dt.time(0))
    rng = rng if rng in RANGES else "today"
    return rng, RANGES[rng], _start(rng, now), None


def data(s, rng: str = "today", app_id: str = "", now: Optional[dt.datetime] = None,
         start_day=None, end_day=None) -> dict:
    now = now or now_ist()
    rng, range_name, start, end = _span(rng, now, start_day, end_day)
    names = agent_names()
    A = m.CallAttempt
    where = [A.started_at >= start]
    if end:
        where.append(A.started_at < end)
    if app_id:
        where.append(A.app_id == app_id)
    conn = A.status == "connected"

    by_status = dict(s.execute(select(A.status, func.count()).where(*where).group_by(A.status)).all())
    attempted = sum(by_status.values())
    connected = by_status.get("connected", 0)
    called = s.scalar(select(func.count(func.distinct(A.loan_no))).where(*where, A.loan_no != "")) or 0
    reached = s.scalar(select(func.count(func.distinct(A.loan_no))).where(*where, conn, A.loan_no != "")) or 0
    promised = s.scalar(select(func.count(func.distinct(A.loan_no))).where(
        *where, conn, A.disposition.in_(sorted(PROMISE_CODES)))) or 0
    talk = s.scalar(select(func.avg(A.duration)).where(*where, conn)) or 0

    # results of connected calls, in Vastu's words
    res = Counter()
    for app, code, n in s.execute(select(A.app_id, A.disposition, func.count()).where(*where, conn)
                                  .group_by(A.app_id, A.disposition)).all():
        res[label(code or "na", _bot_of(app))] += n
    top = res.most_common(8)
    rest = sum(res.values()) - sum(n for _, n in top)
    results = [{"label": k, "n": n} for k, n in top] + ([{"label": "Other", "n": rest}] if rest else [])

    # campaigns: the last 7 in the range, oldest first
    C = m.PlatformCampaign
    rows = s.execute(select(A.campaign_id, func.count(), func.min(A.started_at), func.max(A.started_at))
                     .where(*where, A.campaign_id != "").group_by(A.campaign_id)).all()
    conn_by = dict(s.execute(select(A.campaign_id, func.count()).where(*where, conn, A.campaign_id != "")
                             .group_by(A.campaign_id)).all())
    meta = {c.campaign_id: c for c in s.scalars(select(C).where(C.campaign_id.in_([r[0] for r in rows])))} if rows else {}
    camps = []
    for cid, n, first, last in rows:
        c = meta.get(cid)
        k = conn_by.get(cid, 0)
        camps.append({"id": cid, "name": c.name if c else cid, "agent": names.get(c.app_id, c.app_id) if c else "",
                      "day": first.strftime("%d %b"), "first": first.isoformat(), "last": last.strftime("%d %b %H:%M"),
                      "attempted": n, "connected": k, "not_connected": n - k, "pickup": _pct(k, n),
                      "status": c.status if c else ""})
    camps.sort(key=lambda c: c["first"])
    recent = camps[-7:]

    # live: campaigns running now, or with a call in the last 15 minutes
    live_ids = {c.campaign_id for c in s.scalars(select(C).where(C.status == "running"))}
    live_ids |= {cid for cid, in s.execute(select(A.campaign_id).where(
        A.started_at >= now - LIVE_WINDOW, A.campaign_id != "").distinct()).all()}
    live, today = [], dt.datetime.combine(now.date(), dt.time(0))
    for cid in sorted(live_ids):
        c = s.get(C, cid)
        if app_id and c and c.app_id != app_id:
            continue
        n = s.scalar(select(func.count()).where(A.campaign_id == cid, A.started_at >= today)) or 0
        k = s.scalar(select(func.count()).where(A.campaign_id == cid, conn, A.started_at >= today)) or 0
        lastc = s.scalar(select(func.max(A.started_at)).where(A.campaign_id == cid))
        live.append({"name": c.name if c else cid, "agent": names.get(c.app_id, c.app_id) if c else "",
                     "attempted": n, "connected": k, "pickup": _pct(k, n),
                     "last": lastc.strftime("%H:%M") if lastc else "-",
                     "status": "Calling" if (c and c.status == "running") or (lastc and lastc >= now - LIVE_WINDOW) else "Waiting"})

    # calls by hour on the newest day in the range that had calls
    day = s.scalar(select(func.max(A.started_at)).where(*where))
    hours = []
    if day:
        d0 = dt.datetime.combine(day.date(), dt.time(0))
        per = {h: [0, 0] for h in range(24)}
        for t, st in s.execute(select(A.started_at, A.status).where(*where, A.started_at >= d0,
                                                                     A.started_at < d0 + dt.timedelta(days=1))).all():
            per[t.hour][0 if st == "connected" else 1] += 1
        used = [h for h, v in per.items() if sum(v)] or [9]
        hours = [{"hour": f"{h:02d}:00", "connected": per[h][0], "not_connected": per[h][1]}
                 for h in range(min(used), max(used) + 1)]
        day = day.strftime("%d %b")

    agents = [{"id": a, "name": names.get(a, a)} for a, in s.execute(select(A.app_id).distinct()).all()]
    agents.sort(key=lambda a: a["name"])
    synced = last_sync(s)
    return {
        "range": rng, "range_name": range_name,
        "start": start.date().isoformat(), "end": ((end or now) - dt.timedelta(seconds=1)).date().isoformat(), "agent": app_id, "agents": agents,
        "updated": now.strftime("%H:%M:%S"), "synced": synced.strftime("%d %b %H:%M:%S") if synced else None,
        "kpis": {"attempted": attempted, "connected": connected, "pickup": _pct(connected, attempted),
                 "called": called, "reached": reached, "reached_pct": _pct(reached, called),
                 "promised": promised, "talk": round(talk)},
        "not_connected": [{"label": NC[k], "n": by_status.get(k, 0)} for k in NC],
        "results": results, "campaigns": recent, "all_campaigns": len(camps), "live": live,
        "hours": hours, "hours_day": day,
    }
