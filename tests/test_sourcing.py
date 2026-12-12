from decimal import Decimal

import pytest

from core.binding import BindingMismatchError
from core.models import Disposition as D
from core.models import Intent
from domains.b2b_healthcare_sourcing.pipeline import landed_cost
from domains.loader import load_domain, DOMAINS_DIR

PARAMS = load_domain(DOMAINS_DIR / "b2b_healthcare_sourcing" / "domain.yaml").config.params


def quote(cp, q, qty, term, juris, **extra):
    return cp.handle(Intent(tenant_id="tenant_demo", domain="b2b_healthcare_sourcing", action="generate_quote", query=q,
                            params={"quantity": qty, "incoterm": term, **extra}, jurisdiction=juris))


@pytest.mark.parametrize("term,buyer", [("EXW", 5), ("FOB", 4), ("CIF", 2), ("DAP", 1), ("DDP", 0)])
def test_incoterm_splits_who_pays_but_not_the_landed_total(term, buyer):
    lc = landed_cost(Decimal("10.00"), 1000, Decimal("0.50"), Decimal("0.03"), term, PARAMS)
    assert len(lc["buyer_elements"]) == buyer
    base = landed_cost(Decimal("10.00"), 1000, Decimal("0.50"), Decimal("0.03"), "DDP", PARAMS)
    assert lc["total"] == base["total"]
    assert lc["seller_invoice"] + lc["buyer_direct"] == lc["total"]


def test_landed_cost_arithmetic_is_exact_decimal():
    lc = landed_cost(Decimal("24.90"), 500, Decimal("0.55"), Decimal("0"), "CIF", PARAMS)
    assert lc["parts"]["goods"] == Decimal("12450.00") and lc["parts"]["insurance"] == Decimal("62.25")
    assert lc["total"] == Decimal("13157.25")


def test_expired_cert_supplier_is_excluded_and_cheapest_eligible_wins(cp):
    r = quote(cp, "pulse oximeters", 500, "CIF", "EU_MDR")
    assert r.disposition == D.AUTO_EXECUTE
    assert r.action_payload["supplier_id"] == "sup:nordic"
    assert any(e["supplier"] == "sup:aurora" for e in r.structured["excluded"])
    assert "EXPIRED on 2025-01-31" in r.answer
    assert r.binding is not None


def test_destination_changes_eligible_supplier(cp):
    assert quote(cp, "pulse oximeters", 1000, "EXW", "US_FDA").action_payload["supplier_id"] == "sup:aurora"
    assert quote(cp, "pulse oximeters", 200, "DAP", "SG_HSA").action_payload["supplier_id"] == "sup:pacific"


def test_moq_not_met_excludes_unless_uplift_allowed(cp):
    r = quote(cp, "pulse oximeters", 50, "CIF", "SG_HSA")
    assert r.disposition == D.DENY and any("MOQ not met" in str(e) for e in r.structured["excluded"])
    up = quote(cp, "pulse oximeters", 50, "CIF", "SG_HSA", allow_moq_uplift=True)
    assert up.disposition == D.ESCALATE and up.action_payload["quantity"] == 100


def test_value_threshold_and_ceiling_escalate(cp):
    big = quote(cp, "nitrile gloves", 20000, "DDP", "EU_MDR")
    assert big.disposition == D.ESCALATE and any("QUOTE_ABOVE_THRESHOLD" in x for x in big.envelope.reasons)
    ceil = quote(cp, "pulse oximeters", 500, "CIF", "EU_MDR", price_ceiling_usd=10)
    assert ceil.disposition == D.ESCALATE and any("PRICE_ABOVE_CEILING" in x for x in ceil.envelope.reasons)


def test_no_compliant_supplier_and_missing_inputs_deny(cp):
    assert quote(cp, "infusion pumps", 50, "FOB", "EU_MDR").disposition == D.DENY
    assert quote(cp, "pulse oximeters", 500, "XYZ", "EU_MDR").disposition == D.DENY
    assert cp.handle(Intent(tenant_id="t", domain="b2b_healthcare_sourcing", action="generate_quote", query="pulse oximeters")).disposition == D.DENY


def test_bound_quote_executes_and_tamper_is_rejected(cp):
    r = quote(cp, "pulse oximeters", 500, "CIF", "EU_MDR")
    tampered = {**r.action_payload, "unit_price": "1.00"}
    with pytest.raises(BindingMismatchError):
        cp.execute_bound(r.binding, tampered)
    out = cp.execute_bound(r.binding, dict(r.action_payload))
    assert out["status"] == "quote_issued" and out["total_usd"] == "13157.25"
    assert [e["type"] for e in cp.audit.entries() if e["type"] != "disposition"] == ["execution_rejected", "executed"]


def test_escalated_quote_binding_issued_only_after_genuine_review(cp):
    r = quote(cp, "nitrile gloves", 20000, "DDP", "EU_MDR")
    cp.queue.open_review(r.escalation_id, "finance_1")
    out = cp.resolve_escalation(r.escalation_id, "finance_1", True, "Verified duty basis and budget owner approval on file.", True)
    assert cp.execute_bound(out["binding"], r.action_payload)["status"] == "quote_issued"
