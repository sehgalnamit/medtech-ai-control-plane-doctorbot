import pytest

from domains.doctorbot.calculators import (
    PatientContext, apply_dosing_rule, ckd_epi_2021, cockcroft_gault, extract_patient,
)
from ontology.semantic_resolver import SemanticResolver


def test_resolver_normalises_brands_synonyms_codes_and_plurals(resolver: SemanticResolver):
    res = resolver.resolve("Coumadin plus paracetamol, T2DM, N18.5, LOINC 62238-1, pulse oximeters, CIF to the EU")
    by = {(c.vocab, c.code): c for c in res.concepts}
    assert by[("RxNorm", "11289")].node_id == "drug:coumadin" and by[("RxNorm", "11289")].kind == "brand"
    assert by[("RxNorm", "161")].node_id == "ing:acetaminophen"            # paracetamol synonym
    assert by[("ICD-10", "E11.9")].extra["snomed"] == "44054006"           # ICD-10 <-> SNOMED CT crosswalk
    assert by[("ICD-10", "N18.5")].extra["icd11"] == "GB61"
    assert by[("LOINC", "62238-1")].name == "eGFR"
    assert ("IMDRF/GMDN", "GMDN-ILL-0001") in by                           # plural tolerance
    assert ("Incoterms 2020", "CIF") in by and ("Jurisdiction", "EU_MDR") in by


def test_resolver_rxcui_and_snomed_code_lookup(resolver):
    assert resolver.resolve("rxcui 11289").concepts[0].node_id == "ing:warfarin"
    assert any(c.node_id == "cond:E11.9" and c.vocab == "SNOMED CT" for c in resolver.resolve("sct 44054006").concepts)


def test_resolver_does_not_match_ordinary_words(resolver):
    assert resolver.resolve("Can a patient take it?").concepts == []


def test_unresolved_drug_like_tokens_and_suggestions(resolver):
    res = resolver.resolve("is zorvexamab ok with warfarin")
    assert res.unresolved_drug_candidates == ["zorvexamab"]
    assert "warfarin" in resolver.closest("warfarn")


def test_atc_lineage_and_rollup(resolver):
    assert [c for c, _ in resolver.atc_lineage("B01AA03")] == ["B", "B01", "B01A", "B01AA", "B01AA03"]
    assert {"warfarin", "aspirin", "apixaban"} <= set(resolver.atc_members("B01"))


def test_ckd_epi_and_cockcroft_gault_reference_values():
    assert ckd_epi_2021(1.6, 70, "female") == pytest.approx(34.5, abs=0.3)
    assert ckd_epi_2021(1.0, 60, "male") == pytest.approx(85.9, abs=0.6)
    assert cockcroft_gault(70, 68, 1.6, "female") == pytest.approx(35.1, abs=0.2)


def test_patient_extraction_from_text_and_param_override():
    p = extract_patient("70-year-old 68 kg female, serum creatinine 1.6, potassium 5.4", {})
    assert (p.age, p.weight_kg, p.sex, p.serum_creatinine, p.potassium) == (70, 68, "female", 1.6, 5.4)
    assert p.egfr == pytest.approx(34.5, abs=0.3) and p.crcl is not None
    assert extract_patient("pregnant 30 yo", {"age": 31}).age == 31
    assert extract_patient("patient is pregnant", {}).pregnant is True


METFORMIN = {"type": "renal_egfr", "bands": [
    {"egfr_min": 45, "text": "standard"}, {"egfr_min": 30, "egfr_max": 45, "text": "limited"}, {"egfr_max": 30, "text": "no", "contraindicated": True}]}


@pytest.mark.parametrize("egfr,expect,contra", [(60, "standard", False), (45, "standard", False), (44.9, "limited", False), (30, "limited", False), (29.9, "no", True)])
def test_renal_band_boundaries(egfr, expect, contra):
    out = apply_dosing_rule(METFORMIN, PatientContext(egfr=egfr))
    assert expect in out.text and out.contraindicated is contra


def test_dosing_reports_missing_inputs_and_caps_weight_dose():
    assert apply_dosing_rule(METFORMIN, PatientContext()).missing
    rule = {"type": "weight_based", "mg_per_kg_per_dose": 15, "max_single_dose_mg": 1000, "max_daily_mg": 4000, "interval_hours": 6}
    assert "1000 mg per dose" in apply_dosing_rule(rule, PatientContext(weight_kg=80)).text
    assert "600 mg per dose" in apply_dosing_rule(rule, PatientContext(weight_kg=40)).text
    assert apply_dosing_rule(rule, PatientContext()).missing == ["weight_kg"]
    assert apply_dosing_rule({"type": "static"}, PatientContext()) is None
