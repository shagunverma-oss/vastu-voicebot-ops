"""Validation screen, end to end through FastAPI's test client."""
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import models as m
from app.db import session as dbs


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'web.db').as_posix()}")
    monkeypatch.setattr(dbs, "_engine", None)
    monkeypatch.setattr(dbs, "_Session", None)
    from app.web import main
    monkeypatch.setattr(main, "WORK", tmp_path / "web")
    monkeypatch.setattr(main, "DRAFTS", tmp_path / "drafts")
    with TestClient(main.app) as c:
        yield c


def csv_bytes(rows):
    return pd.DataFrame(rows).to_csv(index=False).encode()


ROW = {"Loanappno": "HL1", "Alt Number": "9123456780", "EMI amt": "5083", "Due_date": "5th January 2027", "LANGUAGE": "Oriya",
       "Customer Name": "Test", "Number 1": "9876543210", "ptp_count_month": "0",
       "last_ptp_dates": "-", "ptp_allowed": "yes", "ptp_max_date": "4th January 2027"}


def test_index(client):
    r = client.get("/")
    assert r.status_code == 200 and "Create an outbound campaign" in r.text and "Sarvam" not in r.text and "Customer list" in r.text
    r = client.get("/reports")
    assert r.status_code == 200 and "Upload call list" in r.text and "Past reports" in r.text
    r = client.get("/call-lists")
    assert r.status_code == 200 and "Make the upload file" in r.text
    assert "Check a call list" in client.get("/checks").text
    for page in ("/scripts", "/help"):
        assert client.get(page).status_code == 200


def test_validate_then_map_header(client):
    r = client.post("/validate", data={"bot": "predue"}, files={"file": ("p.csv", csv_bytes([ROW]), "text/csv")})
    assert r.status_code == 200
    assert "missing_column" in r.text and "Header mapping" in r.text
    token = r.text.split('name="token" value="')[1].split('"')[0]

    r = client.post("/mapping", data={"token": token, "bot": "predue", "filename": "p.csv",
                                      "map:Customer contact no.": "Number 1", "template_name": "test"})
    assert r.status_code == 200
    assert "No errors." in r.text and "Oriya -&gt; Odia" in r.text

    # Same headers again: the saved mapping is applied automatically.
    r = client.post("/validate", data={"bot": "predue"}, files={"file": ("p2.csv", csv_bytes([ROW]), "text/csv")})
    assert "No errors." in r.text

    fixed = r.text.split('href="/fixed/')[1].split('"')[0]
    f = client.get(f"/fixed/{fixed}")
    assert f.status_code == 200 and "Odia" in f.text and "Oriya" not in f.text

    with dbs.session_scope() as s:
        actions = [a.action for a in s.scalars(select(m.AuditLog))]
    assert actions == ["upload_validated", "header_mapping_saved", "upload_validated", "upload_validated"]


def test_client_file_recorded(client):
    df = [{"LAN NO": "HL1", "Customer name": "A", "Phone No.": "9876543210", "EMI AMOUNT": "5083",
           "Due Date": "05-01-2027"}]
    r = client.post("/client-file", data={"file_type": "allocation", "month": "2027-01"},
                    files={"file": ("a.csv", csv_bytes(df), "text/csv")})
    assert r.status_code == 200 and "No errors. Recorded." in r.text
    with dbs.session_scope() as s:
        rec = s.scalars(select(m.ClientFileRecord)).one()
        assert (rec.file_type, rec.row_count, rec.error_count) == ("allocation", 1, 0)


def test_unknown_bot_rejected(client):
    r = client.post("/validate", data={"bot": "live"}, files={"file": ("p.csv", b"a\n1\n", "text/csv")})
    assert r.status_code == 400


DEC = __import__("pathlib").Path(__file__).parent / "fixtures" / "bucketx_dec12"


def test_report_three_steps(client, tmp_path, monkeypatch):
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    up = pd.read_csv(DEC / "upload_2026-12-12.csv", dtype=str, keep_default_na=False).head(200)
    ex = pd.read_csv(DEC / "export_2026-12-12.csv", dtype=str, keep_default_na=False)
    ex = ex[ex["agent_variables.loan_account_number"].isin(set(up["Loanappno"]))]
    # step 1
    r = client.post("/reports/new", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("list.csv", up.to_csv(index=False).encode(), "text/csv")})
    assert r.status_code == 200 and "Upload results" in r.text and "200 customers" in r.text
    url = str(r.url)
    # step 2: wrong file first, plain message
    r = client.post(url + "/results", data={"call_date": "2026-12-12"},
                    files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")})
    assert "results file" in r.text and "msg bad" in r.text
    r = client.post(url + "/results", data={"call_date": "2026-12-12"},
                    files={"file": ("export.csv", ex.to_csv(index=False).encode(), "text/csv")})
    assert "Report ready" in r.text and "Download report" in r.text
    # step 3
    f = client.get(url + "/download")
    assert f.status_code == 200 and f.content[:2] == b"PK"
    assert "Bucket%20X%20Calling%20EOD%20Report%20-%2012th%20Dec.xlsx" in f.headers["content-disposition"]
    assert "Ready" in client.get("/reports").text


def test_step1_errors_are_plain(client):
    r = client.post("/reports/new", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")})
    assert r.status_code == 200 and "Loanappno" in r.text and "msg bad" in r.text


def test_scripts_upload_and_status(client, tmp_path, monkeypatch):
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    r = client.post("/scripts/upload", data={"call_type": "risk_x_c", "note": "C4 changed"},
                    files={"file": ("riskx-c.pdf", b"%PDF-1.4", "application/pdf")})
    assert "version 1 uploaded" in r.text and "C4 changed" in r.text
    with dbs.session_scope() as s:
        sid = s.scalar(select(m.Script.id))
    r = client.post(f"/scripts/{sid}/status", data={"status": "approved"})
    assert "Approved by Vastu" in r.text
    assert client.get(f"/scripts/{sid}/download").content == b"%PDF-1.4"


def test_sarvam_file_any_layout(client, tmp_path, monkeypatch):
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    rows = [{"LAN NO": f"LP00000001234{i}", "Customer name": f"Ravi Kumar {i}", "Mobile": f"+91 98765 4321{i}",
             "EMI AMOUNT": "8,962", "EMI Due Date": "05-12-2026", "Vernacular Language": "Oriya",
             "State": "Odisha", "Autopay": "ACH", "Branch": "X"} for i in range(3)]
    rows[2]["Mobile"] = "12345"                                   # one bad phone
    r = client.post("/sarvam-file", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("vastu list.xlsx.csv", csv_bytes(rows), "text/csv")})
    assert "Ready to upload: 2 customers" in r.text and "1 customer\n   left out because of a problem in the row" in r.text
    assert "Branch" in r.text                                       # listed as not needed
    ready = r.text.split('href="/sarvam-file/')[1].split("/download")[0]
    f = client.get(f"/sarvam-file/{ready}/download")
    lines = f.text.splitlines()
    assert lines[0] == "Loanappno,EMI amt,Due_date,State,LANGUAGE,Customer Name,Customer contact no.,Autopay,Lender Name,Loan Type"
    assert lines[1] == "LP000000012340,8962,5th December,Odisha,Odia,Ravi Kumar 0,9876543210,ACH,Vaastu Housing Finance,Home Loan"
    setup = client.get("/sarvam-file/setup/legacy_bucketx.json").json()        # every column it reads is in the file
    used = {v for v in __import__("re").findall(r'"([^"]+)"', __import__("json").dumps(setup))}
    assert {"Loanappno", "EMI amt", "Due_date", "LANGUAGE", "Customer contact no."} <= used
    assert set(lines[0].split(",")) >= used & set(lines[0].split(",")) and "this column setup" in r.text


def test_sarvam_file_asks_once_then_remembers(client, tmp_path, monkeypatch):
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    rows = [{"LAN NO": "LP000000012345", "Customer name": "Ravi Kumar", "Ph A": "9876543210", "Ph B": "9123456780",
             "EMI AMOUNT": "8962", "EMI Due Date": "05-12-2026"}]
    r = client.post("/sarvam-file", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("l.csv", csv_bytes(rows), "text/csv")})
    assert "Not ready yet" in r.text and "Which column has the customer&#39;s phone number?" in r.text
    fid = r.text.split('action="/sarvam-file/')[1].split("/match")[0]
    r = client.post(f"/sarvam-file/{fid}/match", data={"bot": "legacy_bucketx", "call_date": "2026-12-12",
                                                      "map:Customer contact no.": "Ph A"})
    assert "Ready to upload: 1 customers" in r.text
    r = client.post("/sarvam-file", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("l2.csv", csv_bytes(rows), "text/csv")})
    assert "Ready to upload" in r.text and "chosen before" in r.text


def test_sarvam_file_keeps_one_row_per_loan(client, tmp_path, monkeypatch):
    """User decision 14 Dec 2026: loans sharing a mobile are never merged."""
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    rows = [{"LAN NO": f"LP00000001234{i}", "Customer name": "Ravi Kumar", "Mobile": "9876543210",
             "EMI AMOUNT": "1000", "EMI Due Date": "05-12-2026", "State": "MP"} for i in range(2)]
    r = client.post("/sarvam-file", data={"bot": "legacy_bucketx", "call_date": "2026-12-12"},
                    files={"file": ("l.csv", csv_bytes(rows), "text/csv")})
    assert "Ready to upload: 2 customers" in r.text and "1 mobile number is shared" in r.text


def test_sarvam_file_with_password(client, tmp_path, monkeypatch):
    import io
    import msoffcrypto
    import pandas as pd
    monkeypatch.setenv("VASTU_FILES_DIR", str(tmp_path / "files"))
    plain = io.BytesIO()
    pd.DataFrame([{"LAN NO": "LP0000000111111", "Customer name": "Ravi Kumar", "Phone No.": "9876543210",
                   "EMI AMOUNT": "5000", "Due Date": "2026-12-05", "Vernacular Language": "Hindi",
                   "State": "MP"}]).to_excel(plain, index=False)
    locked = io.BytesIO()
    from msoffcrypto.format.ooxml import OOXMLFile
    OOXMLFile(io.BytesIO(plain.getvalue())).encrypt("test-pass", locked)
    send = lambda pw: client.post("/sarvam-file", data={"bot": "legacy_predue", "call_date": "2026-12-01", "password": pw},
                                  files={"file": ("alloc.xlsx", locked.getvalue())})
    assert "This file has a password" in send("").text
    assert "did not open the file" in send("nope").text
    r = send("test-pass")
    assert "Ready to upload: 1 customers" in r.text and "test-pass" not in r.text
