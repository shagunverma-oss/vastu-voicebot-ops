"""Command line entry points. Output is ASCII only (hard rule).

  python -m app.cli stage-table [--out out/]          5 sample loans, 1 Jan - 31 Mar 2027
  python -m app.cli build --date 2027-01-12 [--out out/uploads]   uploads from the synthetic portfolio
  python -m app.cli validate FILE --bot BOT            check an upload file
  python -m app.cli client-file FILE --type TYPE       check a client file
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

import pandas as pd

from app import synthetic
from app.calendar.speech import to_date
from app.portfolio import compress, label, simulate

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "synthetic"

SAMPLES = [
    ("unpaid_to_mar", 5, "Unpaid Jan-Mar, 5th cycle"),
    ("cleared_feb", 10, "Feb presentation clears, 10th cycle"),
    ("paid_in_1b", 5, "Pays on re-presentation day, 5th cycle"),
    ("cleared_mar", 5, "Mar presentation clears, 5th cycle"),
    ("death_mid_jan", 10, "Death reported mid-January, 10th cycle"),
]


def _ascii(s: str) -> str:
    return s.encode("ascii", "replace").decode("ascii")


def stage_table(out_dir: Path) -> None:
    portfolio, _, issues = synthetic.load(FIX)
    if issues:
        sys.exit(f"synthetic fixtures have {len(issues)} validation errors")
    start, end = dt.date(2027, 1, 1), dt.date(2027, 3, 31)
    sim = simulate(portfolio, start, end)
    loans = [synthetic.loan_no(s, c, 0) for s, c, _ in SAMPLES]

    days = pd.date_range(start, end).date
    grid = pd.DataFrame({"date": days})
    for ln in loans:
        grid[ln] = [label(sim[ln][d]) or "-" for d in days]
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "stage_table_2027Q1.csv"
    grid.to_csv(csv_path, index=False)

    lines = []
    for (s, c, desc), ln in zip(SAMPLES, loans):
        lines.append(f"{ln}  ({desc})")
        for a, b, lab in compress(sim[ln]):
            span = a.strftime("%d %b") if a == b else f"{a:%d %b} - {b:%d %b}"
            lines.append(f"    {span:<17} {lab}")
        lines.append("")
    text = "\n".join(lines)
    (out_dir / "stage_table_2027Q1.txt").write_text(text, encoding="ascii")
    print(_ascii(text))
    print(f"day-by-day grid: {csv_path}")


def build(call_date: dt.date, out_dir: Path) -> None:
    from app.uploads.builder import build_uploads, write_uploads
    portfolio, _, _ = synthetic.load(FIX)
    result = build_uploads(portfolio, call_date)
    paths = write_uploads(result, out_dir)
    for bot, up in result.uploads.items():
        print(f"{bot:<15} rows={len(up.frame):<5} blocked={len(up.blocked)}")
    print(f"not called: {len(result.not_called)}")
    for p in paths:
        print(f"wrote {p}")


def validate(path: Path, bot: str) -> None:
    from app.validation.upload import validate_upload_file
    res = validate_upload_file(path, bot)
    print(f"{path.name}: {res.row_count} rows, {res.error_count} errors, {res.warning_count} warnings, "
          f"{res.fixed_count} fixed")
    for i in res.issues[:200]:
        print(_ascii(f"  {i.severity:<7} {i.code:<22} row={i.row} col={i.column} {i.message}"))


def client_file(path: Path, ftype: str) -> None:
    from app.validation.client_files import validate_client_file
    res = validate_client_file(path, ftype)
    print(f"{path.name}: {res.row_count} rows, ok={res.ok}, mapped={res.header_map}")
    for i in res.issues[:200]:
        print(_ascii(f"  {i.severity:<7} {i.code:<18} row={i.row} col={i.column} {i.message}"))


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m app.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stage-table"); s.add_argument("--out", default="out")
    s = sub.add_parser("build"); s.add_argument("--date", required=True); s.add_argument("--out", default="out/uploads")
    s = sub.add_parser("validate"); s.add_argument("file"); s.add_argument("--bot", required=True)
    s = sub.add_parser("client-file"); s.add_argument("file"); s.add_argument("--type", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "stage-table":
        stage_table(Path(a.out))
    elif a.cmd == "build":
        build(to_date(a.date), Path(a.out))
    elif a.cmd == "validate":
        validate(Path(a.file), a.bot)
    elif a.cmd == "client-file":
        client_file(Path(a.file), a.type)


if __name__ == "__main__":
    main()
