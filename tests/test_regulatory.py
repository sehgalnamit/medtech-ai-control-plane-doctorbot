from datetime import date

from core.models import Disposition as D
from core.models import Intent


def reg(cp, q, action="pathway_lookup", as_of=None, **kw):
    return cp.handle(Intent(tenant_id="tenant_demo", domain="regulatory_copilot", action=action, query=q, as_of=as_of, **kw))


def test_checklist_validation_lists_missing_documents_with_clauses(cp):
    r = reg(cp, "Pulse oximeter for EU MDR", "validate_submission_checklist",
            params={"submitted_documents": ["technical documentation", "gspr checklist", "risk management file", "labeling"]})
    assert r.disposition == D.ESCALATE and r.envelope.matched_policies == ["P-RC-01"]
    rep = r.structured["report"]["EU_MDR"]
    assert rep["risk_class"] == "Class IIb" and len(rep["missing"]) == 6
    assert "MISSING mandatory document" in r.answer and "Annex XIV" in r.answer


def test_complete_checklist_is_auto_execute(cp):
    first = reg(cp, "N95 respirator US FDA", "pathway_lookup")
    docs = first.structured["report"]["US_FDA"]["required"]
    titles = [cp.graph.get_vertex(d, "t").properties["doc_key"] for d in docs]
    r = reg(cp, "N95 respirator US FDA", "validate_submission_checklist", params={"submitted_documents": titles})
    assert r.disposition == D.AUTO_EXECUTE and r.structured["report"]["US_FDA"]["missing"] == []


def test_device_specific_documents_apply_only_to_matching_devices(cp):
    samd = reg(cp, "clinical decision support software US FDA").structured["report"]["US_FDA"]["required"]
    pulse = reg(cp, "pulse oximeter US FDA").structured["report"]["US_FDA"]["required"]
    assert "doc:software_documentation" in samd and "doc:software_documentation" not in pulse


def test_qsr_is_superseded_by_qmsr_on_the_effective_date(cp):
    before = reg(cp, "N95 respirator US FDA", as_of=date(2025, 6, 1))
    after = reg(cp, "N95 respirator US FDA", as_of=date(2026, 6, 1))
    assert "doc:qms_us_qsr" in before.structured["report"]["US_FDA"]["required"] and "doc:qms_us_qmsr" not in before.structured["report"]["US_FDA"]["required"]
    assert "doc:qms_us_qmsr" in after.structured["report"]["US_FDA"]["required"] and "doc:qms_us_qsr" not in after.structured["report"]["US_FDA"]["required"]


def test_mdd_rule_never_surfaces_after_mdr_and_vice_versa(cp):
    after = reg(cp, "pulse oximeter EU", as_of=date(2026, 6, 1))
    assert after.disposition == D.AUTO_EXECUTE and "MDD" not in after.answer
    before = reg(cp, "pulse oximeter EU", as_of=date(2020, 1, 1))
    assert before.disposition == D.DENY  # historical MDD rule has no checklist data -> refuse to guess


def test_uncovered_jurisdiction_or_device_denies(cp):
    assert reg(cp, "blood glucose monitoring system EU MDR").disposition == D.DENY
    assert reg(cp, "pulse oximeter").disposition == D.DENY                         # no jurisdiction supplied
    assert reg(cp, "teleportation device EU").disposition == D.DENY                # unknown device
    assert reg(cp, "pulse oximeter EU", "validate_submission_checklist").disposition == D.DENY  # no submitted docs


def test_multi_jurisdiction_report(cp):
    r = reg(cp, "N95 respirator for US FDA and Singapore HSA")
    assert set(r.structured["report"]) == {"US_FDA", "SG_HSA"}
