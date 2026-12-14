import datetime as dt

import pandas as pd
import pytest

from app import config
from app.calendar.speech import speech_date, to_date
from app.validation.client_files import validate_frame
from app.validation.common import looks_like_payment_detail, norm_phone
from app.validation.upload import validate_upload_frame


def good_1c_row(**kw):
    row = {"Loanappno": "HL1", "EMI amt": "5083", "Due_date": "5th January 2027", "State": "Odisha",
           "LANGUAGE": "Hindi", "Customer Name": "Test", "Customer contact no.": "9876543210",
           "Autopay": "ACH", "Lender Name": "Vastu Housing Finance", "Loan Type": "Home Loan",
           "ptp_count_month": "0", "last_ptp_dates": "-", "ptp_allowed": "yes",
           "ptp_max_date": "15th January 2027", "representation_date": "10th January 2027",
           "total_charges": "590", "waiver_amount": "0"}
    row.update(kw)
    return row


def check(rows, bot="charges_1c", mapping=None, call_date=None):
    return validate_upload_frame(pd.DataFrame(rows), bot, mapping, call_date or dt.date(2027, 1, 7))


def codes(res, sev=None):
    return sorted(i.code for i in res.issues if sev is None or i.severity == sev)


def test_clean_file_has_no_issues():
    res = check([good_1c_row(), good_1c_row(Loanappno="HL2", **{"Customer contact no.": "9876543211"})])
    assert res.issues == [] and res.ok


def test_blank_waiver_is_an_error_zero_is_fine():
    res = check([good_1c_row(waiver_amount="")])
    assert codes(res) == ["blank_waiver"]
    assert check([good_1c_row(waiver_amount="0")]).ok


@pytest.mark.parametrize("phone,result", [("98765", "bad_phone"), ("+91 98765 43210", "phone"),
                                          ("09876543210", "phone"), ("9876543210.0", "phone")])
def test_phones(phone, result):
    res = check([good_1c_row(**{"Customer contact no.": phone})])
    assert codes(res) == [result]


def test_oriya_fixed_to_odia():
    res = check([good_1c_row(LANGUAGE="Oriya")])
    assert codes(res, "fixed") == ["language"]
    assert res.frame.at[0, "LANGUAGE"] == "Odia"
    assert res.ok


def test_representation_date_must_be_due_plus_5():
    res = check([good_1c_row(representation_date="11th January 2027")])
    assert codes(res) == ["representation_date"]


def test_iso_dates_fixed_to_speech():
    res = check([good_1c_row(Due_date="2027-01-05")])
    assert codes(res) == ["date_format"]
    assert res.frame.at[0, "Due_date"] == "5th January 2027"


def test_duplicates():
    res = check([good_1c_row(), good_1c_row()])
    assert codes(res) == ["duplicate_loan", "duplicate_phone"]
    assert codes(res, "error") == ["duplicate_loan"]


def test_known_column_name_is_matched_automatically():
    row = good_1c_row()
    row["Mobile Number"] = row.pop("Customer contact no.")
    res = check([row])
    assert res.ok and res.how["Customer contact no."] == "known"


def test_column_found_from_its_values():
    row = good_1c_row()
    row["Ref 7"] = row.pop("Customer contact no.")
    res = check([row])
    assert res.ok and res.header_map["Customer contact no."] == "Ref 7" and res.how["Customer contact no."] == "values"


def test_ambiguous_column_is_asked_then_remembered():
    row = good_1c_row()
    phone = row.pop("Customer contact no.")
    row["Ref A"], row["Ref B"] = phone, "9123456780"       # two columns look like phones
    res = check([row])
    assert "missing_column" in codes(res, "error")
    assert set(res.unmapped) == {"Ref A", "Ref B"} and len(res.ready) == 0
    fixed = check([row], mapping={"Customer contact no.": "Ref A"})
    assert fixed.ok and fixed.how["Customer contact no."] == "saved" and fixed.unmapped == ["Ref B"]


def test_dashboard_fills_ptp_and_representation_columns():
    row = good_1c_row()
    for h in ("ptp_count_month", "last_ptp_dates", "ptp_allowed", "ptp_max_date", "representation_date"):
        row.pop(h)
    res = check([row], call_date=dt.date(2027, 1, 12))
    assert res.ok, res.issues
    r = res.ready.iloc[0]
    assert (r["ptp_count_month"], r["last_ptp_dates"], r["ptp_allowed"]) == ("0", "-", "yes")
    assert r["ptp_max_date"] == "15th January 2027"
    assert r["representation_date"] == speech_date(to_date(row["Due_date"]) + dt.timedelta(days=5))


def test_bad_rows_left_out_with_reason():
    good, bad = good_1c_row(), good_1c_row(Loanappno="HL2", **{"Customer contact no.": "12345"})
    res = check([good, bad])
    assert len(res.ready) == 1 and res.ready.iloc[0]["Loanappno"] == good["Loanappno"]
    assert list(res.left_out["Row in your file"]) == [3]
    assert "10 digits" in res.left_out.iloc[0]["Why it was left out"]


def test_live_bucket_x_layout():
    """A file for the live Bucket X bot: the dashboard renames columns and writes
    'Due_date' the way that bot's lists have it ("5th December")."""
    import pandas as pd
    from app.validation.upload import validate_upload_frame
    df = pd.DataFrame([{"LAN NO": "LP0000000123456", "Customer name": "Ravi Kumar", "Mobile": "+91 98765 43210",
                        "EMI AMOUNT": "8,962", "EMI Due Date": "05-12-2026", "Vernacular Language": "Oriya",
                        "State": "Odisha", "Autopay": "ACH"}])
    res = validate_upload_frame(df, "legacy_bucketx", call_date=dt.date(2026, 12, 12))
    assert res.ok, res.issues
    r = res.ready.iloc[0]
    assert list(res.ready.columns) == ["Loanappno", "EMI amt", "Due_date", "State", "LANGUAGE", "Customer Name",
                                       "Customer contact no.", "Autopay", "Lender Name", "Loan Type"]
    assert (r["Due_date"], r["LANGUAGE"], r["Customer contact no."]) == ("5th December", "Odia", "9876543210")
    assert (r["Lender Name"], r["Loan Type"]) == ("Vaastu Housing Finance", "Home Loan")


def test_blank_last_ptp_dates_is_an_error():
    assert codes(check([good_1c_row(last_ptp_dates="")])) == ["blank_value"]


def test_ptp_values_checked():
    res = check([good_1c_row(ptp_allowed="maybe", ptp_count_month="3")])
    assert codes(res) == ["bad_value", "bad_value"]


def test_upi_and_links_rejected():
    res = check([good_1c_row(**{"Customer Name": "pay to vastu@okicici"})])
    assert codes(res) == ["payment_detail"]
    assert looks_like_payment_detail("https://pay.example.com/x")
    assert not looks_like_payment_detail("Vastu Housing Finance")


def test_dpd_overdue_enums():
    row = {c["header"]: "x" for c in config.cohort("dpd_overdue")["columns"]}
    row.update(good_1c_row())
    row.update(segment="1-30", cycle_status="cleared", message_stage="legal", overdue_emis="1",
               total_overdue="5083")
    res = check([row], bot="dpd_overdue")
    bad = sorted(i.column for i in res.issues if i.code == "bad_value")
    assert bad == ["message_stage", "segment"]


def test_norm_phone():
    assert norm_phone("919876543210") == "9876543210"
    assert norm_phone("") is None


# --- client files -------------------------------------------------------------

def test_allocation_with_client_headers():
    df = pd.DataFrame([{"LAN NO": "HL1", "Customer name": "A", "Phone No. ": "9876543210",
                        "Vernacular Language": "Oriya", "EMI AMOUNT": "5,083", "Due Date": "05-01-2027",
                        "State": "Odisha", "Vendor": "Resollect", "Branch": "X"}])
    res = validate_frame(df, "allocation")
    assert res.ok
    assert res.data.iloc[0]["language"] == "Odia"
    assert res.data.iloc[0]["emi_amount"] == 5083.0
    assert [i.code for i in res.issues] == ["unmapped_header", "language"]


def test_client_file_missing_column_and_duplicates():
    res = validate_frame(pd.DataFrame([{"LAN NO": "HL1"}]), "allocation")
    assert not res.ok and {i.code for i in res.issues} == {"missing_column"}
    df = pd.DataFrame([{"LAN NO": "HL1", "Total Charges": 590, "Waiver Amount": 0}] * 2)
    assert [i.code for i in validate_frame(df, "charges_waiver").issues] == ["duplicate_loan"]


@pytest.mark.parametrize("seg,ok", [("1-29", True), ("1 - 30", True), ("30-59", True), ("60-89", False)])
def test_segments(seg, ok):
    df = pd.DataFrame([{"LAN NO": "HL1", "Customer Name": "A", "Phone No.": "9876543210", "EMI AMOUNT": 1,
                        "Cycle": 5, "DPD Bucket": seg, "Overdue EMIs": 1, "Total Overdue": 1, "Total Charges": 0}])
    assert validate_frame(df, "dpd_allocation").ok is ok


def test_vastu_raw_layout_needs_no_help():
    """Vastu's raw Risk-X layout (PROSPECTCODE, APPLICANT Name, Region, co-applicant
    phones, no language): language from the region, Autopay ACH, names tidied.
    The same rules rebuilt the real 12 Dec Bucket X list (all but 26 hand-edited names)."""
    import pandas as pd
    from app.validation.upload import validate_upload_frame
    df = pd.DataFrame([{"PROSPECTCODE": "LP0000000111111", "Region": "Pune", "Branch": "B1",
                        "APPLICANT Name": "SOHAN  K.", "INSTALMENT_NO": "12", "DUE_DATE": "2026-12-05 00:00:00",
                        "EMI_AMT": "8962", "Reason Disc": "Insufficient Funds",
                        "APPLICANT Name Mobile no": "9876543210", "CO-APPLICANT-1": "X Y",
                        "CO-APPLICANT-1 No.": "9123456780"},
                       {"PROSPECTCODE": "LP0000000222222", "Region": "Atlantis", "Branch": "B2",
                        "APPLICANT Name": "RITA DEVI", "INSTALMENT_NO": "3", "DUE_DATE": "2026-12-10 00:00:00",
                        "EMI_AMT": "4000", "Reason Disc": "", "APPLICANT Name Mobile no": "9876500000",
                        "CO-APPLICANT-1": "", "CO-APPLICANT-1 No.": ""}])
    res = validate_upload_frame(df, "legacy_bucketx", call_date=dt.date(2026, 12, 12))
    assert not res.missing_headers
    r = res.ready.iloc[0]
    assert (r["Customer Name"], r["LANGUAGE"], r["State"], r["Due_date"], r["Autopay"]) == \
        ("SOHAN K", "Marathi", "Pune", "5th December", "ACH")
    assert r["Customer contact no."] == "9876543210"            # applicant, not co-applicant
    assert res.ready.iloc[1]["LANGUAGE"] == "Hindi"             # handover rule: other regions -> Hindi
    assert "Atlantis" in " ".join(i.message for i in res.issues if i.code == "language_guessed")


def test_branch_name_in_name_column_is_left_out():
    import pandas as pd
    from app.validation.upload import validate_upload_frame
    base = {"PROSPECTCODE": "LP0000000111111", "Region": "MP", "Branch": "INDORE", "DUE_DATE": "2026-12-05",
            "EMI_AMT": "5000", "APPLICANT Name Mobile no": "9876543210"}
    df = pd.DataFrame([{**base, "APPLICANT Name": "Indore"},
                       {**base, "PROSPECTCODE": "LP0000000222222", "APPLICANT Name": "Ravi Kumar",
                        "APPLICANT Name Mobile no": "9876500000"}])
    res = validate_upload_frame(df, "legacy_bucketx", call_date=dt.date(2026, 12, 12))
    assert len(res.ready) == 1 and "branch name" in res.left_out.iloc[0]["Why it was left out"]


def test_collection_region_beats_region_and_product_is_not_loan_type():
    """Bucket X 14 Nov layout: Region 'North' plus Collection_Region 'UP 1'; Product codes."""
    import pandas as pd
    from app.validation.upload import validate_upload_frame
    df = pd.DataFrame([{"LAN": "LP0000000111111", "Region": "North", "Collection_Region": "Pune", "Product": "HL-X",
                        "Full Name": "Ravi Kumar", "EMI": "5000", "Mobile No": "9876543210", "Due_date": "2026-11-05"}])
    res = validate_upload_frame(df, "legacy_bucketx", call_date=dt.date(2026, 11, 14))
    r = res.ready.iloc[0]
    assert (r["State"], r["LANGUAGE"], r["Loan Type"]) == ("Pune", "Marathi", "Home Loan")
