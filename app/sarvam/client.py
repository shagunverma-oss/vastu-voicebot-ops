"""Read-only access to Sarvam: call results from the Analytics API.

This client can only READ. It sends GET requests to the analytics address and
nothing else, so it cannot start, change, pause or cancel a campaign or edit an
agent. Launching (Phase 3+) will be a separate module with its own approvals.

Settings come from the environment (or the project's .env file):
  SARVAM_API_KEY       made in Sarvam: Settings -> API Key (never commit it)
  SARVAM_ORG_ID
  SARVAM_WORKSPACE_ID

API: https://docs.sarvam.ai/voice-agents/api/analytics/attempts.md
  GET /api/analytics/v1/{org}/{workspace}/{app_id}/attempts
  start_datetime / end_datetime (ISO with offset), limit <= 1000, offset.
  Response times are UTC with no offset.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

import httpx
import pandas as pd

BASE = "https://apps.sarvam.ai/api/analytics"
PAGE = 1000
MAX_PAGES = 500                    # 500,000 attempts: far above any one day
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class SarvamError(Exception):
    """A plain sentence for the dashboard."""


@dataclass(frozen=True)
class SarvamSettings:
    api_key: str
    org_id: str
    workspace_id: str

    def __repr__(self) -> str:          # never print the key
        return f"SarvamSettings(org_id={self.org_id!r}, workspace_id={self.workspace_id!r}, api_key=***)"


def _env_file() -> dict[str, str]:
    out = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def settings() -> Optional[SarvamSettings]:
    """None when Sarvam is not set up (the dashboard then asks for the export file)."""
    file = _env_file()
    get = lambda k: (os.environ.get(k) or file.get(k) or "").strip()
    key, org, ws = get("SARVAM_API_KEY"), get("SARVAM_ORG_ID"), get("SARVAM_WORKSPACE_ID")
    return SarvamSettings(key, org, ws) if key and org and ws else None


class SarvamReader:
    """GET-only client for the Analytics API."""

    def __init__(self, cfg: SarvamSettings, transport: Optional[httpx.BaseTransport] = None,
                 sleep: Callable[[float], None] = time.sleep, tries: int = 4):
        self.cfg, self.sleep, self.tries = cfg, sleep, tries
        self.http = httpx.Client(base_url=BASE, transport=transport, timeout=60,
                                 headers={"X-API-Key": cfg.api_key, "Accept": "application/json"})

    def _get(self, path: str, params: dict) -> dict:
        for attempt in range(self.tries):
            try:
                r = self.http.get(path, params=params)
            except httpx.HTTPError:
                if attempt == self.tries - 1:
                    raise SarvamError("Couldn't reach the calling platform. Check the internet connection and try again.")
                self.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code in (401, 403):
                raise SarvamError("The calling platform did not accept the API key, or it is not for this workspace. "
                                  "Check SARVAM_API_KEY, SARVAM_ORG_ID and SARVAM_WORKSPACE_ID.")
            if r.status_code in (429, 500, 502, 503, 504) and attempt < self.tries - 1:
                wait = float(r.headers.get("Retry-After") or 2 ** attempt)
                self.sleep(min(wait, 60))
                continue
            raise SarvamError(f"The calling platform returned an error ({r.status_code}). Try again in a few minutes, "
                              "or upload the results file instead.")
        raise SarvamError("The calling platform is busy. Try again in a few minutes, or upload the results file instead.")

    def attempts(self, app_id: str, start: dt.datetime, end: dt.datetime,
                 filters: Optional[list[dict]] = None) -> list[dict]:
        """Every call attempt of one agent between start and end (both inclusive)."""
        path = f"/v1/{self.cfg.org_id}/{self.cfg.workspace_id}/{app_id}/attempts"
        params = {"start_datetime": start.isoformat(), "end_datetime": end.isoformat(),
                  "limit": PAGE, "sort_by": "attempt_id", "sort_order": "asc"}   # unique: pages never shift
        if filters:
            params["filter_conditions"] = json.dumps(filters)
        items: list[dict] = []
        for page in range(MAX_PAGES):
            body = self._get(path, {**params, "offset": page * PAGE})
            got = body.get("items") or []
            items += got
            if not got or len(items) >= int(body.get("total") or 0):
                return items
        raise SarvamError("Too many calls to fetch in one go. Upload the results file instead.")

    def day_attempts(self, app_id: str, day: dt.date, campaign_id: Optional[str] = None) -> list[dict]:
        """One calling day (IST), without dashboard playground test calls;
        only one campaign's calls when campaign_id is given."""
        start = dt.datetime.combine(day, dt.time(0, 0), IST)
        end = dt.datetime.combine(day, dt.time(23, 59, 59), IST)
        filters = [{"field": "is_debug_call", "operator": "equals", "value": "false"}]
        if campaign_id:
            filters.append({"field": "campaign_id", "operator": "equals", "value": campaign_id})
        return self.attempts(app_id, start, end, filters=filters)


AV = "agent_variables."


def attempts_to_frame(items: list[dict], app_id: str) -> pd.DataFrame:
    """API attempts -> the columns of Sarvam's 'unified report' export, so the
    report is built exactly as from a downloaded file. Times stay UTC with a Z
    (the parser turns them into IST)."""
    rows = []
    for a in items:
        if int(a.get("is_debug_call") or 0) == 1:
            continue
        if not a.get("connectivity_status"):
            # Never dialled: a retry still queued when the campaign ended
            # ("Campaign Ended", no start time). Sarvam's export leaves these out.
            continue
        z = lambda k: (str(a[k]) + ("" if str(a[k]).endswith("Z") or "+" in str(a[k]) else "Z")) if a.get(k) else ""
        row = {"app_id": app_id, "interaction_id": a.get("interaction_id") or "",
               "attempt_id": a.get("attempt_id") or "", "campaign_id": a.get("campaign_id") or "",
               "cohort_id": a.get("cohort_id") or "", "app_version": a.get("app_version") or "",
               "user_contact": a.get("user_contact") or "", "user_contact_hashed": a.get("user_contact_hashed") or "",
               "connectivity_status": a.get("connectivity_status") or "", "attempted_at": z("attempted_at"),
               "start_datetime": z("start_datetime"), "end_datetime": z("end_datetime"),
               "duration_in_seconds": a.get("duration_in_seconds") or 0, "ended_by": a.get("ended_by") or "",
               "retry_attempt": a.get("retry_attempt") or "", "language_name": a.get("language_name") or ""}
        for k, v in (a.get("agent_variables") or {}).items():
            row[AV + k] = "" if v is None else (json.dumps(v) if isinstance(v, (dict, list)) else v)
        rows.append(row)
    return pd.DataFrame(rows)
