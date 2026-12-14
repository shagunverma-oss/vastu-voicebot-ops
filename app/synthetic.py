"""Synthetic Jan-Mar 2027 portfolio (PLAN.md Phase 1, acceptance 3).

Nine scenarios x two cycles x three copies = 54 loans. The generator writes the
client files that would produce each scenario, using the client's own header
spellings, so the test runs the real intake path:
files -> validators -> load_portfolio -> engine.

All names and phones are fake.
"""
from __future__ import annotations

import datetime as dt
import json
import random
from pathlib import Path

import pandas as pd

D = dt.date

SCENARIOS = [
    "paid_on_due",          # pays on the due date
    "paid_in_1a",           # bounces, pays 2 days later during 1A
    "paid_in_1b",           # bounces twice, pays on the re-presentation day
    "represent_cleared",    # bounces, clears on re-presentation
    "cleared_feb",          # unpaid all January, Feb presentation clears
    "unpaid_to_mar",        # unpaid Jan, Feb and Mar
    "two_broken_ptps",      # as unpaid_to_mar, with two broken promises in January
    "cleared_mar",          # unpaid Jan and Feb, Mar presentation clears
    "death_mid_jan",        # death reported in 1C
]

LANGS = ["Hindi", "Oriya", "Telugu", "Kannada", "Marathi", "Tamil", "Gujrati"]
MONTHS = {"2027-01": (2027, 1), "2027-02": (2027, 2), "2027-03": (2027, 3)}


def loan_no(scenario: str, cycle: int, copy: int) -> str:
    return f"SYN{SCENARIOS.index(scenario):02d}C{cycle:02d}N{copy}"


def build(seed: int = 7) -> dict:
    rnd = random.Random(seed)
    files = {}  # (type, month) -> rows
    ledger, dnc, index = [], {}, []

    def add(ftype, month, row):
        files.setdefault((ftype, month), []).append(row)

    for s in SCENARIOS:
        for cycle in (5, 10):
            for copy in range(3):
                ln = loan_no(s, cycle, copy)
                emi = rnd.choice([3150, 4275, 5083, 6400, 8912.5])
                phone = f"9{rnd.randrange(10**8, 10**9):09d}"
                lang = rnd.choice(LANGS)
                index.append({"loan_no": ln, "scenario": s, "cycle": cycle})
                due = D(2027, 1, cycle)
                rep = due + dt.timedelta(days=5)

                add("allocation", "2027-01", {"LAN NO": ln, "Customer name": f"Synthetic {ln}",
                    "State": "Odisha" if lang == "Oriya" else "Rajasthan", "Vernacular Language": lang,
                    "EMI AMOUNT": emi, "Due Date": due.strftime("%d-%m-%Y"), "Phone No. ": phone,
                    "Vendor": "Resollect"})
                if s == "paid_on_due":
                    add("payments", "2027-01", {"LAN NO": ln, "Payment Date": due.isoformat(), "Amount": emi})
                    continue
                add("bounce", "2027-01", {"LAN NO": ln, "Bounce Date": due.isoformat(), "Bounce Reason": "Insufficient funds"})
                if s == "paid_in_1a":
                    add("payments", "2027-01", {"LAN NO": ln, "Payment Date": (due + dt.timedelta(days=2)).isoformat(), "Amount": emi})
                    continue
                result = "Cleared" if s == "represent_cleared" else "Bounced"
                add("representation_result", "2027-01", {"LAN NO": ln, "Status": result, "Representation Date": rep.isoformat()})
                if s == "represent_cleared":
                    continue
                if s == "paid_in_1b":
                    add("payments", "2027-01", {"LAN NO": ln, "Payment Date": rep.isoformat(), "Amount": emi})
                    continue
                add("charges_waiver", "2027-01", {"LAN NO": ln, "Total Charges": 590, "Waiver Amount": rnd.choice([0, 295, 590])})
                if s == "death_mid_jan":
                    dnc[ln] = (rep + dt.timedelta(days=3)).isoformat()   # reported on the 2nd day of 1C
                if s == "two_broken_ptps":
                    for call, ptp, bot in ((due + dt.timedelta(days=2), due + dt.timedelta(days=3), "prerep_1a"),
                                           (rep, rep + dt.timedelta(days=1), "postrep_1b")):
                        ledger.append({"loan_no": ln, "call_date": call.isoformat(), "ptp_date": ptp.isoformat(), "bot": bot})

                for month, segment, emis in (("2027-02", "1-29", 1), ("2027-03", "30-59", 2)):
                    y, m = MONTHS[month]
                    add("dpd_allocation", month, {"LAN NO": ln, "Customer Name": f"Synthetic {ln}", "Phone No.": phone,
                        "Vernacular Language": lang, "EMI AMOUNT": emi, "Cycle": cycle, "DPD Bucket": segment,
                        "Overdue EMIs": emis, "Total Overdue": emi * emis, "Total Charges": 590 * emis})
                    cleared = (s == "cleared_feb" and month == "2027-02") or (s == "cleared_mar" and month == "2027-03")
                    add("presentation_result", month, {"LAN NO": ln, "Status": "Cleared" if cleared else "Bounced",
                        "Presentation Date": D(y, m, cycle).isoformat()})
                    if cleared:
                        break

    return {"files": files, "ledger": ledger, "dnc": dnc, "index": index}


def write(out_dir: Path, seed: int = 7) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    b = build(seed)
    for (ftype, month), rows in b["files"].items():
        pd.DataFrame(rows).to_csv(out_dir / f"{month}_{ftype}.csv", index=False)
    (out_dir / "ptp_ledger.json").write_text(json.dumps(b["ledger"], indent=1))
    (out_dir / "dnc.json").write_text(json.dumps(b["dnc"], indent=1))
    (out_dir / "loans.json").write_text(json.dumps(b["index"], indent=1))


def load(out_dir: Path):
    """Read the synthetic CSVs back through the validators into a Portfolio."""
    from app.calendar.speech import to_date
    from app.domain import PtpEntry
    from app.portfolio import ClientFile, load_portfolio
    from app.validation.client_files import validate_client_file

    files, issues = [], []
    for path in sorted(out_dir.glob("2027-*_*.csv")):
        month, ftype = path.stem.split("_", 1)
        res = validate_client_file(path, ftype)
        issues += [(path.name, i) for i in res.issues if i.severity == "error"]
        files.append(ClientFile(ftype, month, res.data))
    ledger = [PtpEntry(r["loan_no"], to_date(r["call_date"]), to_date(r["ptp_date"]), r["bot"])
              for r in json.loads((out_dir / "ptp_ledger.json").read_text())]
    dnc = {k: to_date(v) for k, v in json.loads((out_dir / "dnc.json").read_text()).items()}
    index = json.loads((out_dir / "loans.json").read_text())
    return load_portfolio(files, dnc=dnc, ledger=ledger), index, issues


if __name__ == "__main__":
    import sys
    write(Path(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/synthetic"))
