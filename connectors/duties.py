"""Import-duty lookup. Rates carry a verification status; unverified rates make quotes ESCALATE (never silently assumed).

Sources:
* US: USITC Harmonized Tariff Schedule JSON/CSV export that YOU download (hts.usitc.gov blocks scripted access) -> `import_hts_file()`.
* Other destinations: the bundled curated table (`connectors/data/duties_curated.csv`), marked verified=false until a customs broker confirms.
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path
from typing import Any

CURATED = Path(__file__).parent / "data" / "duties_curated.csv"
FIELDS = ["hs_code", "destination", "rate_pct", "verified", "source", "note"]


class DutyTable:
    def __init__(self, rows: list[dict[str, Any]] | None = None):
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows or []:
            self.rows[(str(r["hs_code"]), r["destination"])] = r

    @classmethod
    def load(cls, *paths: Path) -> "DutyTable":
        t = cls()
        for p in paths:
            if p and Path(p).exists():
                with Path(p).open(encoding="utf-8", newline="") as fh:
                    for r in csv.DictReader(fh):
                        r["rate_pct"] = float(r["rate_pct"])
                        r["verified"] = str(r["verified"]).strip().lower() in ("1", "true", "yes")
                        t.rows[(r["hs_code"].strip(), r["destination"].strip())] = r
        return t

    def lookup(self, hs_code: str, destination: str) -> dict[str, Any] | None:
        hs = re.sub(r"\D", "", hs_code)
        for n in (len(hs), 6, 4):
            row = self.rows.get((hs[:n], destination))
            if row:
                return row
        return None


def parse_rate(general: str) -> float | None:
    g = (general or "").strip().lower()
    if g == "free":
        return 0.0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)%", g)
    return float(m.group(1)) if m else None  # compound / specific duties are not modelled


def import_hts_file(path: Path, out_csv: Path) -> int:
    """Convert a USITC HTS JSON export (list of {htsno, general, description}) to the duty CSV; keeps 6-digit and longer lines with an ad valorem/Free rate."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = []
    for r in data if isinstance(data, list) else data.get("results", []):
        hs = re.sub(r"\D", "", str(r.get("htsno", "")))
        rate = parse_rate(r.get("general", ""))
        if len(hs) >= 6 and rate is not None:
            rows.append({"hs_code": hs, "destination": "US_FDA", "rate_pct": rate, "verified": True, "source": "USITC HTS (user-supplied export)", "note": str(r.get("description", ""))[:80]})
    existing = []
    if out_csv.exists():
        with out_csv.open(encoding="utf-8", newline="") as fh:
            existing = [r for r in csv.DictReader(fh) if not (r["destination"] == "US_FDA" and r["source"].startswith("USITC"))]
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(existing + rows)
    return len(rows)
