from datetime import datetime, timedelta, timezone

import pytest

from core.finops.circuit_breaker import BreakerLimits, CircuitBreakerTripped, RequestBreaker
from core.finops.meter import FinOpsMeter, FinOpsPricing, RequestRecord
from core.finops import roi_model
from core.govops.policy_gateway import PolicyGateway, ToolDenied, ToolRunner
from core.govops.telemetry import AuditLog, Tracer
from core.hitl.escalation_queue import EscalationQueue, ReviewStatus, RubberStampError
from core.hitl.readiness import ReadinessInputs, evaluate_readiness
from core.models import Disposition as D
from core.models import Intent, Signal, strictest
from domains.loader import DomainRegistry, load_domain, DOMAINS_DIR
from core.control_plane import ControlPlane
from core.settings import Settings


def test_strictest_is_fail_closed():
    assert strictest(D.AUTO_EXECUTE, D.ESCALATE) == D.ESCALATE
    assert strictest(D.ESCALATE, D.DENY, D.AUTO_EXECUTE) == D.DENY
    assert strictest() == D.AUTO_EXECUTE


def test_registry_discovers_all_domain_packs():
    assert DomainRegistry.load_all().names() == ["b2b_healthcare_sourcing", "doctorbot", "regulatory_copilot"]


def test_policy_gateway_maps_signals_with_strictest_wins():
    cfg = load_domain(DOMAINS_DIR / "doctorbot" / "domain.yaml").config
    pg = PolicyGateway(cfg)
    d = pg.evaluate([Signal(code="DDI_MODERATE", message="m"), Signal(code="DDI_MAJOR", message="M"), Signal(code="UNKNOWN", message="x")])
    assert d.disposition == D.ESCALATE and d.policies == ["P-DB-02", "P-DB-01"]
    assert pg.evaluate([Signal(code="DDI_MAJOR", message="M"), Signal(code="STALE_LABEL", message="s")]).disposition == D.DENY
    assert pg.precheck(Intent(tenant_id="t", domain="doctorbot", action="nope")).disposition == D.DENY


def test_tool_runner_allowlist_and_step_budget():
    br = RequestBreaker(BreakerLimits(max_steps=2))
    tr = ToolRunner(["a"], br, Tracer(), "trace", None)
    assert tr.call("a", lambda: 1) == 1
    with pytest.raises(ToolDenied):
        tr.call("forbidden", lambda: 1)
    tr.call("a", lambda: 1)
    with pytest.raises(CircuitBreakerTripped, match="STEP_LIMIT"):
        tr.call("a", lambda: 1)


def test_breakers_trip_on_retries_tokens_cost_and_wall_clock():
    t = [0.0]
    br = RequestBreaker(BreakerLimits(max_retries=1, max_total_tokens=100, max_cost_usd=0.01, max_wall_seconds=5), clock=lambda: t[0])
    br.retry()
    with pytest.raises(CircuitBreakerTripped, match="RETRY_LIMIT"):
        br.retry()
    with pytest.raises(CircuitBreakerTripped, match="TOKEN_BUDGET"):
        br.add_usage(101, 0)
    br2 = RequestBreaker(BreakerLimits(max_cost_usd=0.01))
    with pytest.raises(CircuitBreakerTripped, match="COST_BUDGET"):
        br2.add_usage(1, 0.02)
    t[0] = 6.0
    with pytest.raises(CircuitBreakerTripped, match="WALL_CLOCK"):
        br.step()


def test_control_plane_denies_on_breaker_and_on_internal_errors(cp):
    dom = cp.registry.get("doctorbot")
    dom.config.finops_limits.max_steps = 1
    r = cp.handle(Intent(tenant_id="t", domain="doctorbot", action="drug_lookup", query="warfarin"))
    assert r.disposition == D.DENY and "CIRCUIT_BREAKER_STEP_LIMIT" in r.envelope.reasons[0]

    cp2 = ControlPlane.build(Settings())
    cp2.registry.get("doctorbot").handler.system1 = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    r2 = cp2.handle(Intent(tenant_id="t", domain="doctorbot", action="drug_lookup", query="warfarin"))
    assert r2.disposition == D.DENY and "INTERNAL_ERROR" in r2.envelope.reasons[0] and r2.answer is None


def test_finops_unit_economics_by_request_use_case_and_tenant():
    m = FinOpsMeter()
    p = FinOpsPricing(revenue_per_request_usd=1.0, infra_cost_per_request_usd=0.1, baseline_manual_minutes=10, labor_cost_per_hour_usd=60)
    for d in (D.AUTO_EXECUTE, D.ESCALATE, D.DENY):
        m.record(RequestRecord(tenant_id="t1", use_case="uc", action="a", disposition=d, inference_cost_usd=0.4, infra_cost_usd=p.infra_cost_per_request_usd,
                               revenue_usd=p.revenue(d), minutes_saved=p.minutes_saved(d), labor_value_usd=p.minutes_saved(d) / 60 * 60))
    tot = m.totals()
    assert tot["requests"] == 3 and tot["revenue_usd"] == 2.0 and tot["cogs_usd"] == pytest.approx(1.5)
    assert tot["gross_margin_pct"] == pytest.approx(25.0) and tot["hours_saved"] == pytest.approx(0.25)
    assert set(m.by_use_case()) == {"uc"} and set(m.by_tenant()) == {"t1"}


def test_hitl_anti_rubber_stamping_controls():
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    q = EscalationQueue(min_review_seconds=10, clock=lambda: now[0])
    it = q.enqueue(tenant_id="t", domain="d", action="a", reviewer_role="pharmacist", reasons=["r"], requested_by="dr_x")
    with pytest.raises(RubberStampError, match="four-eyes"):
        q.open_review(it.item_id, "dr_x")
    with pytest.raises(RubberStampError, match="never opened"):
        q.decide(it.item_id, "rev", True, "long enough rationale here", True)
    q.open_review(it.item_id, "rev")
    with pytest.raises(RubberStampError, match="too fast"):
        q.decide(it.item_id, "rev", True, "long enough rationale here", True)
    now[0] += timedelta(seconds=11)
    with pytest.raises(RubberStampError, match="evidence"):
        q.decide(it.item_id, "rev", True, "long enough rationale here", False)
    with pytest.raises(RubberStampError, match="rationale"):
        q.decide(it.item_id, "rev", True, "ok", True)
    assert q.decide(it.item_id, "rev", True, "Reviewed the cited graph path and monitoring plan.", True).status == ReviewStatus.APPROVED
    with pytest.raises(RubberStampError, match="already"):
        q.decide(it.item_id, "rev", False, "", True)


def test_rubber_stamp_audit_flags_pattern_and_sla_breaches():
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    q = EscalationQueue(min_review_seconds=1, min_rationale_chars=3, clock=lambda: now[0])
    for _ in range(6):
        it = q.enqueue(tenant_id="t", domain="d", action="a", reviewer_role="r", reasons=[], sla_minutes=1)
        q.open_review(it.item_id, "fast_rev")
        now[0] += timedelta(seconds=1)
        q.decide(it.item_id, "fast_rev", True, "ok!", True)
    flags = {f["flag"] for f in q.anti_rubber_stamp_audit()}
    assert {"HIGH_APPROVAL_RATE", "FAST_MEDIAN_DWELL", "THIN_RATIONALES"} <= flags
    stuck = q.enqueue(tenant_id="t", domain="d", action="a", reviewer_role="r", reasons=[], sla_minutes=1)
    now[0] += timedelta(minutes=5)
    assert stuck in q.sla_breaches()


def test_readiness_is_strict_and_logic():
    good = dict(golden_pass_rate=1.0, grounded_ratio=1.0, phi_redaction_enabled=True, tenant_isolation_verified=True, binding_secret_is_default=False,
                api_auth_enabled=True, audit_chain_valid=True, breakers_configured=True, gross_margin_pct=80, avg_latency_ms=10,
                intended_use_documented=True, clinical_validation_signed_off=True, data_licences_recorded=True, change_control_in_place=True,
                human_oversight_defined=True)
    assert evaluate_readiness(ReadinessInputs(**good)).release_ready
    for key in ("clinical_validation_signed_off", "audit_chain_valid", "phi_redaction_enabled"):
        rep = evaluate_readiness(ReadinessInputs(**{**good, key: False}))
        assert not rep.release_ready and sum(g.passed for g in rep.gates) == 4
    assert not evaluate_readiness(ReadinessInputs(**{**good, "critic_bypass_count": 1})).release_ready


def test_demo_environment_is_honestly_not_release_ready(cp):
    rep = cp.readiness()
    assert not rep.release_ready
    assert rep.gates[4].passed is False   # clinical validation / licensing evidence cannot be self-certified


def test_audit_chain_detects_tampering(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    for i in range(3):
        log.append("evt", {"i": i})
    assert log.verify()[0]
    reloaded = AuditLog(tmp_path / "a.jsonl")
    assert reloaded.verify()[0]
    reloaded._entries[1]["payload"]["i"] = 99
    ok, msg = reloaded.verify()
    assert not ok and "altered" in msg
    reloaded._entries[1]["payload"]["i"] = 1
    del reloaded._entries[0]
    assert not reloaded.verify()[0]


def test_tracer_emits_otlp_shaped_spans_with_parenting():
    tr = Tracer()
    tid = tr.new_trace_id()
    with tr.span("root", tid, tenant="t") as root:
        with tr.span("child", tid, root.span_id):
            pass
    spans = tr.export_otlp(tid)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert {s["name"] for s in spans} == {"root", "child"}
    child = next(s for s in spans if s["name"] == "child")
    assert child["parentSpanId"] == root.span_id and len(tid) == 32


def test_roi_model_is_parameterised_and_labelled_illustrative():
    out = roi_model.run_all_illustrative()
    assert "Illustrative" in out["disclaimer"]
    base = roi_model.doctorbot_saas()
    pricier = roi_model.doctorbot_saas(roi_model.DoctorBotSaaSAssumptions(price_per_clinician_month_usd=99))
    assert pricier["gross_margin_pct"] > base["gross_margin_pct"] > 0
    assert roi_model.regulatory_productivity()["payback_months"] > 0 and roi_model.b2b_sourcing()["roi_pct"] > 0
