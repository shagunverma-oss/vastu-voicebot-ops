"""Reports on the main screen and the Scripts page (app/runs.py, app/scripts.py),
on a 400-loan slice of the scrubbed 12 Dec Bucket X files."""
import datetime as dt
import io
from pathlib import Path

import openpyxl
import pandas as pd
import pytest
from sqlalchemy.orm import Session

from app import runs, scripts
from app.db import models as m
from app.db.session import make_engine

DEC = Path(__file__).parent / "fixtures" / "bucketx_dec12"
DAY = dt.date(2026, 12, 12)


@pytest.fixture(scope="module")
def files():
    up = pd.read_csv(DEC / "upload_2026-12-12.csv", dtype=str, keep_default_na=False).head(400)
    ex = pd.read_csv(DEC / "export_2026-12-12.csv", dtype=str, keep_default_na=False)
    ex = ex[ex["agent_variables.loan_account_number"].isin(set(up["Loanappno"]))]
    return up.to_csv(index=False).encode(), ex.to_csv(index=False).encode(), up, ex


@pytest.fixture
def s(tmp_path, monkeypatch):
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    eng = make_engine("sqlite://")
    m.Base.metadata.create_all(eng)
    with Session(eng) as session:
        yield session


def test_full_flow_builds_report(s, files):
    cl, ex, up, exdf = files
    run = runs.new_run(s, "legacy_bucketx", "op")
    assert runs.next_step(s, run)[0] == 1
    runs.add_call_list(s, run, "call list.csv", cl, DAY, "op")
    step, day = runs.next_step(s, run)
    assert step == 2 and day.loans == 400 and run.status == "waiting"
    notes = runs.add_results(s, run, DAY, "export.csv", ex, "op")
    assert runs.next_step(s, run)[0] == 3 and run.status == "ready"
    assert run.summary["loans"] == 400
    assert run.summary["connected"] == exdf[exdf.connectivity_status == "connected"][
        "agent_variables.loan_account_number"].nunique()
    f = s.get(m.StoredFile, run.report_file_id)
    assert f.filename == "Vastu - Bucket X Calling EOD Report - 12th Dec.xlsx"
    wb = openpyxl.load_workbook(io.BytesIO(runs.file_path(f).read_bytes()), read_only=True)
    assert wb.sheetnames == ["Bucket X Sheet Pivot", "Final Bucket X Sheet", "Callback Requests"]
    assert all("summaries are missing" not in n for n in notes)


def test_wrong_bot_results_rejected(s, files):
    cl, ex, *_ = files
    run = runs.new_run(s, "legacy_predue", "op")
    runs.add_call_list(s, run, "list.csv", cl, DAY, "op")
    with pytest.raises(runs.PlainError, match="from Bucket X"):
        runs.add_results(s, run, DAY, "export.csv", ex, "op")


def test_wrong_day_rejected(s, files):
    cl, ex, *_ = files
    run = runs.new_run(s, "legacy_bucketx", "op")
    runs.add_call_list(s, run, "list.csv", cl, DAY + dt.timedelta(days=1), "op")
    with pytest.raises(runs.PlainError, match="It has calls on 12 Dec"):
        runs.add_results(s, run, DAY + dt.timedelta(days=1), "export.csv", ex, "op")


def test_not_a_call_list(s):
    run = runs.new_run(s, "legacy_bucketx", "op")
    with pytest.raises(runs.PlainError, match="Loanappno"):
        runs.add_call_list(s, run, "x.csv", b"a,b\n1,2\n", DAY, "op")


def test_results_before_call_list(s, files):
    run = runs.new_run(s, "legacy_bucketx", "op")
    with pytest.raises(runs.PlainError, match="call list"):
        runs.add_results(s, run, DAY, "export.csv", files[1], "op")


def test_second_day_and_replaced_call_list(s, files):
    cl, ex, up, _ = files
    run = runs.new_run(s, "legacy_bucketx", "op")
    runs.add_call_list(s, run, "list.csv", cl, DAY, "op")
    runs.add_results(s, run, DAY, "export.csv", ex, "op")
    # a second day waiting for results: report stays downloadable for the first day
    runs.add_call_list(s, run, "list2.csv", cl, DAY + dt.timedelta(days=1), "op")
    assert run.status == "waiting" and run.report_file_id
    # replacing day 1's call list clears its results
    runs.add_call_list(s, run, "list-fixed.csv", up.head(10).to_csv(index=False).encode(), DAY, "op")
    assert runs.next_step(s, run)[1].call_date == DAY and run.report_file_id is None


def test_scripts_versions_and_live(s):
    a = scripts.upload(s, "risk_x_b", "Bucket X v1.pdf", b"%PDF-1", "first", "op")
    b = scripts.upload(s, "risk_x_b", "Bucket X v2.docx", b"PK..", "", "op")
    assert (a.version, b.version) == (1, 2)
    assert scripts.live_script(s, "legacy_bucketx").id == b.id      # nothing approved: newest
    scripts.set_status(s, a.id, "approved", "op")
    assert scripts.live_script(s, "legacy_bucketx").id == a.id      # approved beats newer draft
    assert scripts.live_script(s, "predue") is None
    with pytest.raises(runs.PlainError):
        scripts.upload(s, "risk_x_b", "virus.exe", b"MZ", "", "op")


def test_report_records_live_script(s, files):
    cl, ex, *_ = files
    sc = scripts.upload(s, "risk_x_b", "v1.pdf", b"%PDF", "", "op")
    run = runs.new_run(s, "legacy_bucketx", "op")
    runs.add_call_list(s, run, "list.csv", cl, DAY, "op")
    runs.add_results(s, run, DAY, "export.csv", ex, "op")
    assert run.script_id == sc.id
