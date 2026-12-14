"""Deterministic semantic normalisation layer: raw text -> canonical ontology concepts.

Runs BEFORE any LLM call. Vocabularies (RxNorm, ATC, ICD-10/11, LOINC, SNOMED CT, IMDRF/GMDN,
jurisdictions, Incoterms) are crosswalked to knowledge-graph node ids.
"""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

VOCAB_DIR = Path(__file__).parent / "vocabularies"
_TOKEN = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_RXCUI = re.compile(r"rxcui[:\s#]*(\d+)", re.I)
_DRUG_SUFFIXES = (
    "pril", "sartan", "statin", "olol", "cillin", "mycin", "azole", "dipine", "prazole", "formin",
    "parin", "tidine", "oxetine", "zepam", "afil", "mab", "tinib", "gliptin", "gliflozin", "triptan",
    "oxacin", "cycline", "setron", "thiazide", "terol",
)


class ResolvedConcept(BaseModel):
    vocab: str
    code: str
    name: str
    kind: str  # ingredient|brand|condition|lab|device|atc|finding|jurisdiction|incoterm
    node_id: str | None = None
    matched_text: str = ""
    match_type: str = "synonym"  # exact|synonym|brand|code
    confidence: float = 1.0
    extra: dict[str, Any] = Field(default_factory=dict)


class Resolution(BaseModel):
    concepts: list[ResolvedConcept] = Field(default_factory=list)
    unresolved_drug_candidates: list[str] = Field(default_factory=list)

    def by_kind(self, *kinds: str) -> list[ResolvedConcept]:
        return [c for c in self.concepts if c.kind in kinds]

    def node_ids(self) -> set[str]:
        return {c.node_id for c in self.concepts if c.node_id}


def normalise(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class SemanticResolver:
    def __init__(self, vocab_dir: Path | str | None = None, *, rxnorm_path: Path | str | None = None, devices_path: Path | str | None = None):
        self.dir = Path(vocab_dir) if vocab_dir else VOCAB_DIR
        self._rxnorm_path = Path(rxnorm_path) if rxnorm_path else None
        self._devices_path = Path(devices_path) if devices_path else None
        self._index: dict[str, list[ResolvedConcept]] = {}
        self._max_n = 1
        self._by_rxcui: dict[str, ResolvedConcept] = {}
        self._atc: dict[str, str] = {}
        self._rx: list[dict[str, Any]] = []
        self._load()

    # ---- loading ----------------------------------------------------------
    def _read(self, name: str) -> dict[str, Any]:
        return json.loads((self.dir / name).read_text(encoding="utf-8"))

    def _read_rxnorm(self) -> dict[str, Any]:
        if self._rxnorm_path is not None:
            return json.loads(self._rxnorm_path.read_text(encoding="utf-8"))
        return self._read("rxnorm.json")

    def _read_devices(self) -> dict[str, Any]:
        if self._devices_path is not None:
            return json.loads(self._devices_path.read_text(encoding="utf-8"))
        return self._read("imdrf_gmdn.json")

    def _add(self, surface: str, c: ResolvedConcept) -> None:
        toks = normalise(surface)
        if not toks:
            return
        key = " ".join(toks)
        self._max_n = max(self._max_n, len(toks))
        bucket = self._index.setdefault(key, [])
        if not any(x.vocab == c.vocab and x.code == c.code for x in bucket):
            bucket.append(c.model_copy(update={"matched_text": surface}))

    def _load(self) -> None:
        rx = self._read_rxnorm()
        self._rx = rx["concepts"]
        for d in self._rx:
            base = dict(vocab="RxNorm", code=d["rxcui"], extra={"slug": d["slug"], "atc": d["atc"], "class": d["class"]})
            ing = ResolvedConcept(name=d["name"], kind="ingredient", node_id=f"ing:{d['slug']}", match_type="exact", **base)
            self._by_rxcui[d["rxcui"]] = ing
            self._add(d["name"], ing)
            for s in d["synonyms"]:
                self._add(s, ing.model_copy(update={"match_type": "synonym"}))
            for b in d["brands"]:
                brand_slug = re.sub(r"[^a-z0-9]+", "_", b.lower()).strip("_")
                self._add(b, ResolvedConcept(name=b, kind="brand", node_id=f"drug:{brand_slug}", match_type="brand", **base))
        atc = self._read("atc.json")
        self._atc = {c: n for c, n in atc["codes"]}
        for code, name in atc["codes"]:
            c = ResolvedConcept(vocab="ATC", code=code, name=name, kind="atc", node_id=f"atc:{code}", match_type="code")
            if len(code) >= 3:  # level-1 single letters collide with ordinary words ("a")
                self._add(code, c)
            if len(code) < 7:  # level-5 names are substances: RxNorm owns those surfaces
                self._add(name, c.model_copy(update={"match_type": "exact"}))
        for d in self._read("icd10.json")["concepts"]:
            c = ResolvedConcept(vocab="ICD-10", code=d["code"], name=d["name"], kind="condition", node_id=f"cond:{d['code']}",
                                extra={"snomed": d.get("snomed"), "icd11": d.get("icd11")})
            self._add(d["code"], c.model_copy(update={"match_type": "code"}))
            self._add(d["name"], c.model_copy(update={"match_type": "exact"}))
            for s in d["synonyms"]:
                self._add(s, c)
            if d.get("snomed"):
                self._add(d["snomed"], c.model_copy(update={"vocab": "SNOMED CT", "code": d["snomed"], "match_type": "code"}))
        for d in self._read("loinc.json")["concepts"]:
            c = ResolvedConcept(vocab="LOINC", code=d["code"], name=d["short"], kind="lab", node_id=f"lab:{d['code']}",
                                extra={"unit": d["unit"], "long_name": d["name"]})
            self._add(d["code"], c.model_copy(update={"match_type": "code"}))
            for s in d["synonyms"]:
                self._add(s, c)
        for d in self._read("snomed.json")["concepts"]:
            c = ResolvedConcept(vocab="SNOMED CT", code=d["sctid"], name=d["name"], kind="finding", node_id=None)
            self._add(d["sctid"], c.model_copy(update={"match_type": "code"}))
            for s in [d["name"], *d["synonyms"]]:
                self._add(s, c)
        for d in self._read_devices()["concepts"]:
            c = ResolvedConcept(vocab="IMDRF/GMDN", code=d["gmdn_code"], name=d["name"], kind="device", node_id=f"dev:{d['slug']}",
                                extra={"imdrf_category": d["imdrf_category"], "slug": d["slug"]})
            self._add(d["gmdn_code"], c.model_copy(update={"match_type": "code"}))
            self._add(d["name"], c.model_copy(update={"match_type": "exact"}))
            for s in d["synonyms"]:
                self._add(s, c)
        jur = self._read("jurisdictions.json")
        for d in jur["jurisdictions"]:
            c = ResolvedConcept(vocab="Jurisdiction", code=d["code"], name=d["name"], kind="jurisdiction", node_id=f"jur:{d['code']}")
            self._add(d["code"], c.model_copy(update={"match_type": "code"}))
            for s in d["synonyms"]:
                self._add(s, c)
        for t in jur["incoterms"]:
            self._add(t, ResolvedConcept(vocab="Incoterms 2020", code=t, name=t, kind="incoterm", match_type="code"))

    # ---- resolution ---------------------------------------------------------
    def resolve(self, text: str, kinds: set[str] | None = None) -> Resolution:
        concepts: list[ResolvedConcept] = []
        seen: set[tuple[str, str]] = set()

        def push(c: ResolvedConcept) -> None:
            if kinds and c.kind not in kinds:
                return
            k = (c.vocab, c.code)
            if k not in seen:
                seen.add(k)
                concepts.append(c)

        for m in _RXCUI.finditer(text):
            c = self._by_rxcui.get(m.group(1))
            if c:
                push(c.model_copy(update={"match_type": "code", "matched_text": m.group(0)}))

        toks = normalise(text)
        consumed = [False] * len(toks)
        i = 0
        while i < len(toks):
            hit = False
            for n in range(min(self._max_n, len(toks) - i), 0, -1):
                key = " ".join(toks[i : i + n])
                if key not in self._index:
                    key = self._singular_key(toks[i : i + n])
                if key in self._index:
                    for c in self._index[key]:
                        push(c)
                    for j in range(i, i + n):
                        consumed[j] = True
                    i += n
                    hit = True
                    break
            if not hit:
                i += 1
        unresolved = [
            t for t, used in zip(toks, consumed)
            if not used and len(t) >= 7 and t.isalpha() and t.endswith(_DRUG_SUFFIXES)
        ]
        return Resolution(concepts=concepts, unresolved_drug_candidates=list(dict.fromkeys(unresolved)))

    def _singular_key(self, toks: list[str]) -> str:
        """Plural tolerance on the last token only (e.g. 'pulse oximeters' -> 'pulse oximeter')."""
        last = toks[-1]
        if len(last) > 4 and last.endswith("ies"):
            last = last[:-3] + "y"
        elif len(last) > 3 and last.endswith("s") and not last.endswith("ss"):
            last = last[:-1]
        return " ".join([*toks[:-1], last])

    def lookup_code(self, vocab: str, code: str) -> ResolvedConcept | None:
        for bucket in self._index.values():
            for c in bucket:
                if c.vocab == vocab and c.code == code:
                    return c
        return None

    def closest(self, term: str, n: int = 3) -> list[str]:
        """Deterministic 'did you mean' over drug names/brands (never used as grounding)."""
        names = [k for k, v in self._index.items() if any(c.kind in ("ingredient", "brand") for c in v)]
        return difflib.get_close_matches(" ".join(normalise(term)), names, n=n, cutoff=0.6)

    # ---- ATC ------------------------------------------------------------------
    def atc_lineage(self, code: str) -> list[tuple[str, str]]:
        out = []
        for ln in (1, 3, 4, 5, 7):
            if len(code) >= ln and code[:ln] in self._atc:
                out.append((code[:ln], self._atc[code[:ln]]))
        return out

    def atc_members(self, prefix: str) -> list[str]:
        return sorted(d["name"] for d in self._rx if d["atc"].startswith(prefix.upper()))
