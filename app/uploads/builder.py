"""Upload builder: for a call date, one Sarvam-ready CSV per bot.

Headers are exactly those in the bot's cohort config, in its order. A row that
would break a hard rule (blank money field, bad phone, payment detail) is not
written: it goes to `blocked` with the reason, so nothing half-filled reaches
a bot.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from app import config
from app.domain import month_of
from app.ledger.columns import call_row
from app.portfolio import Portfolio
from app.validation.common import (is_blank, looks_like_payment_detail, money_text, norm_language,
                                   norm_phone)


@dataclass
class BotUpload:
    bot: str
    call_date: dt.date
    frame: pd.DataFrame
    blocked: list[tuple[str, str]] = field(default_factory=list)   # (loan_no, reason)
    message_stages: Counter = field(default_factory=Counter)
    thank_you_calls: int = 0


@dataclass
class BuildResult:
    call_date: dt.date
    uploads: dict[str, BotUpload]
    not_called: list[tuple[str, str]]                              # (loan_no, reason)


def _cell(col: dict, value):
    """Format one value for the upload. Returns (text, problem or None)."""
    t = col.get("type")
    if is_blank(value):
        return "", (f"{col['header']} is blank" if col.get("required") else None)
    if t == "money":
        return money_text(value), None
    if t == "phone":
        p = norm_phone(value)
        return (p, None) if p else (str(value), f"phone {value!r} is not 10 digits")
    if col["source"] == "language":
        return norm_language(value), None
    if isinstance(value, float) and value == int(value):
        return str(int(value)), None
    return str(value), None


def build_uploads(p: Portfolio, call_date: dt.date) -> BuildResult:
    month = month_of(call_date)
    rows: dict[str, list[dict]] = {b: [] for b in config.bot_keys()}
    blocked: dict[str, list] = {b: [] for b in config.bot_keys()}
    stages: dict[str, Counter] = {b: Counter() for b in config.bot_keys()}
    thanks: Counter = Counter()
    not_called = []

    for loan_no in sorted(p.loans):
        loan = p.loans[loan_no]
        state = p.state(loan_no, month)
        stage = p.stage(loan_no, call_date)
        if not stage.called:
            not_called.append((loan_no, stage.reason))
            continue
        canon = call_row(loan, state, stage, call_date, p.ledger)
        out, problems = {}, []
        for col in config.cohort(stage.bot)["columns"]:
            text, problem = _cell(col, canon.get(col["source"]))
            if problem:
                problems.append(problem)
            if looks_like_payment_detail(text):
                problems.append(f"{col['header']} looks like a payment link or UPI ID")
            out[col["header"]] = text
        if problems:
            blocked[stage.bot].append((loan_no, "; ".join(problems)))
            continue
        rows[stage.bot].append(out)
        if stage.message_stage:
            stages[stage.bot][stage.message_stage] += 1
        if stage.thank_you:
            thanks[stage.bot] += 1

    uploads = {}
    for bot in config.bot_keys():
        if not rows[bot] and not blocked[bot]:
            continue
        headers = [c["header"] for c in config.cohort(bot)["columns"]]
        uploads[bot] = BotUpload(bot, call_date, pd.DataFrame(rows[bot], columns=headers),
                                 blocked[bot], stages[bot], thanks[bot])
    return BuildResult(call_date, uploads, not_called)


def write_uploads(result: BuildResult, out_dir: Path) -> list[Path]:
    """Write one CSV per bot plus a manifest the approver card will show (Phase 4)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = result.call_date.strftime("%Y%m%d")
    bots = config.bots()["bots"]
    paths, manifest = [], {"call_date": result.call_date.isoformat(), "bots": {},
                           "not_called": len(result.not_called)}
    for bot, up in result.uploads.items():
        path = out_dir / f"{stamp}_{bot}.csv"
        up.frame.to_csv(path, index=False, encoding="utf-8")
        paths.append(path)
        manifest["bots"][bot] = {
            "file": path.name, "rows": len(up.frame), "blocked": up.blocked,
            "message_stage_mix": dict(up.message_stages), "thank_you_calls": up.thank_you_calls,
            "retries": bots[bot]["retries"], "nudge_ids": bots[bot]["nudge_ids"],
            "committed_version": bots[bot]["committed_version"],
        }
    mpath = out_dir / f"{stamp}_manifest.json"
    mpath.write_text(json.dumps(manifest, indent=1), encoding="ascii")
    paths.append(mpath)
    return paths
