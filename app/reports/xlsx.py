"""Workbook helpers: styles, and LibreOffice recalculation so formula cells
carry cached values (PLAN.md section 1). Without LibreOffice the reports are
written with plain values instead (decision P2)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from openpyxl.styles import Alignment, Font, PatternFill

HDR_FILL = PatternFill("solid", fgColor="305496")
HDR_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BODY = Font(name="Calibri", size=11)
BOLD = Font(name="Calibri", size=11, bold=True)
TITLE = Font(name="Calibri", size=14, bold=True, color="305496")
SUBTITLE = Font(name="Calibri", size=10, color="595959")
CENTER_WRAP = Alignment(horizontal="center", vertical="center", wrap_text=True)


def soffice() -> Optional[str]:
    """Path to LibreOffice, or None. LIBREOFFICE_PATH overrides the search."""
    env = os.environ.get("LIBREOFFICE_PATH")
    if env:
        return env if Path(env).exists() else None
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    for p in (r"C:\Program Files\LibreOffice\program\soffice.exe",
              r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"):
        if Path(p).exists():
            return p
    return None


def recalculate(path: Path, timeout: int = 180) -> None:
    """Open and re-save the workbook in headless LibreOffice so every formula
    has a cached value. Raises if LibreOffice is missing or fails."""
    exe = soffice()
    if not exe:
        raise RuntimeError("LibreOffice not found")
    with tempfile.TemporaryDirectory() as tmp:
        profile = Path(tmp) / "profile"
        out = Path(tmp) / "out"
        cmd = [exe, f"-env:UserInstallation=file:///{profile.as_posix().lstrip('/')}", "--headless",
               "--calc", "--convert-to", "xlsx:Calc MS Excel 2007 XML", "--outdir", str(out), str(path)]
        subprocess.run(cmd, check=True, capture_output=True, timeout=timeout)
        produced = out / (path.stem + ".xlsx")
        if not produced.exists():
            raise RuntimeError("LibreOffice produced no file")
        shutil.copyfile(produced, path)
