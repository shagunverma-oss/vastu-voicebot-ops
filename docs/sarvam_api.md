# Sarvam Voice Agents API: findings (14 Dec 2026)

Early notes for Phase 3 (PLAN.md 3.1). Sources: docs.sarvam.ai, including llms.txt, the voice-agents campaign, webhook, analytics and MCP pages, and the voice-agents OpenAPI spec (`/openapi/voice-agents.json`, partly read). Also the old client at `D:\WORK\voice bot\automation\sarvam.py`. **Nothing here has been tested against our workspace yet.**

## Auth and base URLs
- Header: `X-API-Key: <workspace key>`. A bad key returns 403. Keys are self-serve from Sarvam key management. Org-level keys are not supported.
- Scheduling: `https://apps.sarvam.ai/api/scheduling/v1/orgs/{org_id}/workspaces/{workspace_id}/...`
- Analytics: `https://apps.sarvam.ai/api/analytics/v1/{org_id}/{workspace_id}/{app_id}/...`

## Connector operations
| Interface method | Endpoint | Notes |
|---|---|---|
| `create_campaign` | `POST .../campaigns` | `name`, `description` (max 150 chars), `app_config` (`app_id` + **`app_version`**, `attempts_per_second` 0.1-500, `retry_config` max_retries 0-20, `webhook_config`), `start_timestamp` / `end_timestamp`, `allowed_schedule` (start and end time, days, timezone). Created as `scheduled`. |
| `upload_cohort` | `POST .../campaigns/{cid}/cohorts/upload` (multipart) | `name` 1-50 chars `[\w\- ]`, `cohort_file` (CSV), `cohort_transformation_file` (JSON mapping), `cohort_category` = `cohort` or `stop_file`. **Processing is async**: poll `GET .../cohorts/{cohort_id}` (processing / completed / failed; total / valid / rejected) and fetch `GET .../cohorts/{id}/files?file_type=rejected_records`. Alternative: `POST .../cohorts/stream` (JSON, 1-1000 users per call, E.164 phones). |
| `start` / pause / cancel | `PUT .../campaigns/{cid}/status` `{"action": "resume" or "pause" or "cancel"}` | Cancel is terminal. Pause lets in-flight calls finish. `PATCH .../campaigns/{cid}` works only while paused or scheduled. |
| `status` | `GET .../campaigns/{cid}` | States: scheduled, active, paused, ended, cancelled. No progress counters were found: use the attempts endpoint. |
| `download_export` | `GET {analytics}/attempts?start_datetime=&end_datetime=&limit=&offset=&filter_conditions=` | `limit` max 1000. Responses are cached for 60 s. Items carry `agent_variables` (disposition, `ptp_date`, flags), `connectivity_status`, `retry_attempt`, `campaign_id` and `user_contact` (**unmasked**). Transcripts: `/transcripts/{interaction_id}`. Recordings: `/recordings/{interaction_id}`. |
| `agent_version` | not verified | Campaigns run committed versions only. Sarvam's MCP `agents` tool can list and commit agents. The REST endpoint is in the unread part of the spec. |

Webhooks: one POST per attempt, carrying `final_agent_variables` and the transcript. They are signed as `Sarvam-Signature: sha256=HMAC(ts + "." + body)` with a `Sarvam-Timestamp` header; reject any older than 5 minutes. A workspace can have at most 5 webhook configs. You can list deliveries and retry them (up to 200 attempt IDs).

MCP server: `https://mcp.sarvam.ai/voice-agents` (SSO OAuth, 24 h token, 120 calls a minute). Suitable for interactive use, not for the unattended worker.

## Risks for this project
1. **Workspace-wide key.** It can control the live campaigns (`Updated-Tes-8a41e181-dc51`, `Representat-7e4da22e-c407`). Our connector guard is the only protection. Never reuse the old `config.yaml`: it holds the live agent ID and a live campaign ID.
2. **Committed versions only.** None of the 6 bots can launch until they are committed in Sarvam.
3. **Rows can be rejected silently.** Before `resume`, check that the cohort's valid count equals our row count.
4. **The transformation JSON schema is not documented.** Reuse the Cohort Configs JSONs made in the Sarvam UI.
5. **No documented delay for post-call analysis**, plus the 60 s cache. Keep the "wait 15 minutes after the campaign ends" rule. The maximum date range per query is not documented.
6. **Default cap of 10 active or scheduled campaigns per workspace.** 6 bots plus 2 live campaigns is 8. Paused campaigns count too.
7. **DND and calling hours** are not enforced by Sarvam beyond `allowed_schedule`. The org DND list is UI-only (no documented API). Our DNC exclusion and the per-campaign schedule are the real controls.
8. **Webhooks need a public HTTPS endpoint**, which depends on hosting (open question 8). Polling is the fallback.
9. **Undocumented limits:** the numeric rate limits (we only know about 429 + Retry-After), the CSV row cap, and the DND API.

## Still to check before building option A
- The agent list and version REST endpoints (the rest of the OpenAPI spec).
- Whether one campaign per bot per day is better than uploading new cohorts into a standing campaign (the old automation did the latter).
- A read-only test call with a fresh key against a **test** agent.
