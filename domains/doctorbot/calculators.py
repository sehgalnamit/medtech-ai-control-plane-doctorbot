"""Deterministic clinical calculators (System 1). No LLM involvement.

Educational reference implementations - validate against your institution's approved calculators.
"""
from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field


class PatientContext(BaseModel):
    age: float | None = None
    weight_kg: float | None = None
    sex: str | None = None  # "female" | "male"
    serum_creatinine: float | None = None
    egfr: float | None = None
    crcl: float | None = None
    potassium: float | None = None
    alt: float | None = None
    pregnant: bool = False
    notes: list[str] = Field(default_factory=list)

    def labs(self) -> dict[str, float | None]:
        return {"62238-1": self.egfr, "2823-3": self.potassium, "1742-6": self.alt}


def ckd_epi_2021(scr_mg_dl: float, age: float, sex: str) -> float:
    """CKD-EPI 2021 race-free creatinine equation (mL/min/1.73 m2)."""
    female = sex.lower().startswith("f")
    kappa, alpha = (0.7, -0.241) if female else (0.9, -0.302)
    ratio = scr_mg_dl / kappa
    egfr = 142 * (min(ratio, 1) ** alpha) * (max(ratio, 1) ** -1.200) * (0.9938 ** age)
    return egfr * 1.012 if female else egfr


def cockcroft_gault(age: float, weight_kg: float, scr_mg_dl: float, sex: str) -> float:
    crcl = (140 - age) * weight_kg / (72 * scr_mg_dl)
    return crcl * 0.85 if sex.lower().startswith("f") else crcl


_PATTERNS = {
    "age": re.compile(r"(\d{1,3})\s*[- ]?\s*(?:years?|yrs?|y/?o)\b", re.I),
    "weight_kg": re.compile(r"(\d{1,3}(?:\.\d+)?)\s*kg\b", re.I),
    "serum_creatinine": re.compile(r"creatinine\s*(?:of|is|=|:)?\s*(\d+(?:\.\d+)?)", re.I),
    "egfr": re.compile(r"\begfr\s*(?:of|is|=|:)?\s*(\d+(?:\.\d+)?)", re.I),
    "potassium": re.compile(r"potassium\s*(?:of|is|=|:)?\s*(\d+(?:\.\d+)?)", re.I),
    "alt": re.compile(r"\balt\s*(?:of|is|=|:)?\s*(\d+(?:\.\d+)?)", re.I),
}
_PARAM_KEYS = {
    "age": "age", "weight_kg": "weight_kg", "sex": "sex", "serum_creatinine": "serum_creatinine",
    "serum_creatinine_mg_dl": "serum_creatinine", "egfr": "egfr", "potassium": "potassium",
    "potassium_mmol_l": "potassium", "alt": "alt", "alt_u_l": "alt", "pregnant": "pregnant",
}


def extract_patient(query: str, params: dict[str, Any]) -> PatientContext:
    """Deterministic extraction from free text, overridden by explicit params; derives eGFR / CrCl when possible."""
    data: dict[str, Any] = {}
    for key, pat in _PATTERNS.items():
        m = pat.search(query)
        if m:
            data[key] = float(m.group(1))
    sx = re.search(r"\b(female|woman|male|man)\b", query, re.I)
    if sx:
        data["sex"] = "female" if sx.group(1).lower() in ("female", "woman") else "male"
    if re.search(r"\bpregnan", query, re.I):
        data["pregnant"] = True
    for k, v in params.items():
        if k in _PARAM_KEYS and v is not None:
            data[_PARAM_KEYS[k]] = v
    p = PatientContext(**data)
    if p.sex and p.serum_creatinine and p.age:
        if p.egfr is None:
            p.egfr = round(ckd_epi_2021(p.serum_creatinine, p.age, p.sex), 1)
            p.notes.append("eGFR derived with CKD-EPI 2021")
        if p.weight_kg:
            p.crcl = round(cockcroft_gault(p.age, p.weight_kg, p.serum_creatinine, p.sex), 1)
    return p


class DosingOutcome(BaseModel):
    text: str
    contraindicated: bool = False
    missing: list[str] = Field(default_factory=list)
    metrics: dict[str, float] = Field(default_factory=dict)


def _band_hit(b: dict[str, Any], v: float, key: str) -> bool:
    lo, hi = b.get(f"{key}_min"), b.get(f"{key}_max")
    return (lo is None or v >= lo) and (hi is None or v < hi)


def apply_dosing_rule(rule: dict[str, Any] | None, patient: PatientContext) -> DosingOutcome | None:
    """Returns None for static / absent rules (monograph text alone applies)."""
    if not rule or rule.get("type") == "static":
        return None
    t = rule["type"]
    if t in ("renal_egfr", "renal_crcl"):
        key, val, unit, label = (("egfr", patient.egfr, "mL/min/1.73m2", "eGFR") if t == "renal_egfr"
                                 else ("crcl", patient.crcl, "mL/min", "CrCl"))
        if val is None:
            need = ["age", "sex", "serum_creatinine"] + (["weight_kg"] if key == "crcl" else [])
            return DosingOutcome(text=f"Cannot compute {label}; missing patient data.", missing=need)
        for b in rule["bands"]:
            if _band_hit(b, val, key):
                return DosingOutcome(
                    text=f"At {label} {val:g} {unit}: {b['text']}", contraindicated=bool(b.get("contraindicated")),
                    metrics={key: val},
                )
        return DosingOutcome(text=f"No dosing band covers {label} {val:g} {unit}.", missing=[key])
    if t == "weight_based":
        if patient.weight_kg is None:
            return DosingOutcome(text="Cannot compute a weight-based dose; weight is missing.", missing=["weight_kg"])
        raw = rule["mg_per_kg_per_dose"] * patient.weight_kg
        dose = min(raw, rule["max_single_dose_mg"])
        per_day = min(dose * 24 / rule["interval_hours"], rule["max_daily_mg"])
        capped = " (capped at the maximum single dose)" if raw > rule["max_single_dose_mg"] else ""
        return DosingOutcome(
            text=(f"For {patient.weight_kg:g} kg: {dose:g} mg per dose every {rule['interval_hours']} hours{capped}, "
                  f"not exceeding {per_day:g} mg per day"),
            metrics={"dose_mg": dose, "max_daily_mg": per_day},
        )
    return None
