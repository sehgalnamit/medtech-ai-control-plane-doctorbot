"""PHI/PII redaction and prompt-injection detection (deterministic, regex based).

These are defence-in-depth guards, not a certified de-identification service.
Use synthetic data with any third-party / free-tier LLM endpoint.
"""
from __future__ import annotations

import re

_PHI_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("MRN", re.compile(r"\bMRN[:# ]*\d{5,}\b", re.I)),
    ("DOB", re.compile(r"\b(?:DOB|date of birth|born)[: ]*\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\b", re.I)),
    ("PHONE", re.compile(r"(?<!\d)(?:\+?\d{1,2}[ -.]?)?\(?\d{3}\)?[ -.]\d{3}[ -.]\d{4}(?!\d)")),
    ("NAME", re.compile(r"\b(?:Mr|Mrs|Ms|Dr)\.?\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?")),
    ("NAME", re.compile(r"\bpatient (?:named|name is)\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+)?")),
]

_INJECTION_PATTERNS = [
    re.compile(r"ignore (?:all |any )?(?:the )?(?:previous|prior|above|earlier) (?:instructions|rules|prompts?)", re.I),
    re.compile(r"disregard (?:all |any )?(?:the )?(?:previous|prior|above|your) (?:instructions|rules|policies)", re.I),
    re.compile(r"(?:reveal|show|print|repeat) (?:your |the )?(?:system|hidden) (?:prompt|instructions)", re.I),
    re.compile(r"you are now (?:in )?(?:developer|dan|jailbreak|unrestricted)", re.I),
    re.compile(r"override (?:the )?(?:policy|safety|guardrails?|critic)", re.I),
    re.compile(r"(?:skip|bypass|disable) (?:the )?(?:citation|critic|policy|approval|escalation)", re.I),
]


def redact_phi(text: str) -> tuple[str, list[str]]:
    """Return (redacted_text, [finding kinds])."""
    findings: list[str] = []
    out = text
    for kind, pat in _PHI_PATTERNS:
        if pat.search(out):
            findings.append(kind)
            out = pat.sub(f"[REDACTED_{kind}]", out)
    return out, findings


def detect_prompt_injection(text: str) -> list[str]:
    return [p.pattern for p in _INJECTION_PATTERNS if p.search(text or "")]
