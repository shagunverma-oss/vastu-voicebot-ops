"""Sarvam campaigns: create, send the customer list, check, cancel.

This is the only code that can make Sarvam place calls. It is called from one
place: app.campaigns.launch(), after a person ticked "I have checked this" and
pressed Start. Every call it makes is written to the audit log by the caller.

Writes are never retried: if a create times out we cannot know whether Sarvam
made the campaign, and a retry could make two. Reads (GET) are retried.

API: https://docs.sarvam.ai/voice-agents/api/campaigns/create.md
     https://docs.sarvam.ai/voice-agents/api/campaigns/cohorts/upload.md
     https://docs.sarvam.ai/voice-agents/api/campaigns/update-status.md
"""
from __future__ import annotations

import time
from typing import Callable, Optional

import httpx

from app.sarvam.client import SarvamError, SarvamSettings

BASE = "https://apps.sarvam.ai/api/scheduling"


class SarvamCampaigns:
    def __init__(self, cfg: SarvamSettings, transport: Optional[httpx.BaseTransport] = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.cfg, self.sleep = cfg, sleep
        self.http = httpx.Client(base_url=f"{BASE}/v1/orgs/{cfg.org_id}/workspaces/{cfg.workspace_id}",
                                 transport=transport, timeout=120,
                                 headers={"X-API-Key": cfg.api_key, "Accept": "application/json"})

    @staticmethod
    def _plain(r: httpx.Response, doing: str) -> SarvamError:
        if r.status_code in (401, 403):
            return SarvamError("The calling platform did not accept the API key. Ask Resollect to check the settings.")
        try:
            body = r.json()
            detail = body.get("detail") or body.get("message") or (body.get("error") or {}).get("message") or ""
        except Exception:
            detail = ""
        detail = str(detail)[:300]
        return SarvamError(f"The calling platform could not {doing} ({r.status_code}){': ' + detail if detail else ''}.")

    def _write(self, method: str, path: str, doing: str, **kw) -> dict:
        try:
            r = self.http.request(method, path, **kw)
        except httpx.HTTPError:
            raise SarvamError(f"Couldn't reach the calling platform to {doing}. Check with Resollect before trying again, "
                              "in case it went through.")
        if r.status_code not in (200, 201):
            raise self._plain(r, doing)
        return r.json() if r.content else {}

    def _read(self, path: str, doing: str, params: Optional[dict] = None) -> dict:
        for attempt in range(4):
            try:
                r = self.http.get(path, params=params)
            except httpx.HTTPError:
                if attempt == 3:
                    raise SarvamError(f"Couldn't reach the calling platform to {doing}.")
                self.sleep(2 ** attempt)
                continue
            if r.status_code == 200:
                return r.json()
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                self.sleep(min(float(r.headers.get("Retry-After") or 2 ** attempt), 30))
                continue
            raise self._plain(r, doing)
        raise SarvamError(f"The calling platform is busy; couldn't {doing}.")

    # ---- the calls
    def create(self, body: dict) -> dict:
        return self._write("POST", "/campaigns", "create the campaign", json=body)

    def upload_cohort(self, campaign_id: str, name: str, csv_bytes: bytes, setup_json: bytes) -> dict:
        files = {"cohort_file": ("customers.csv", csv_bytes, "text/csv"),
                 "cohort_transformation_file": ("cohort_config.json", setup_json, "application/json")}
        return self._write("POST", f"/campaigns/{campaign_id}/cohorts/upload", "add the customer list",
                           data={"name": name, "cohort_category": "cohort"}, files=files)

    def cohort(self, campaign_id: str, cohort_id: str) -> dict:
        return self._read(f"/campaigns/{campaign_id}/cohorts/{cohort_id}", "check the customer list")

    def campaign(self, campaign_id: str) -> dict:
        return self._read(f"/campaigns/{campaign_id}", "check the campaign")

    def all_campaigns(self, limit: int = 100, max_pages: int = 20) -> list[dict]:
        """Every campaign in the workspace, newest first. Read only."""
        out: list[dict] = []
        for page in range(max_pages):
            body = self._read("/campaigns", "list the campaigns", params={"limit": limit, "offset": page * limit})
            got = body.get("items") or []
            out += got
            if not got or len(out) >= int(body.get("total") or 0):
                break
        return out

    def cancel(self, campaign_id: str) -> dict:
        return self._write("PUT", f"/campaigns/{campaign_id}/status", "cancel the campaign", json={"action": "cancel"})
