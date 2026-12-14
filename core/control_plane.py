"""The AI Control Plane orchestrator.

Request lifecycle (fail-closed at every step):
  1. GovOps pre-check (tenant, action allow-list, prompt-injection)           -> DENY early
  2. System 1: deterministic ontology resolution + graph traversal + calculators (allow-listed, step-counted tools)
  3. Policy gateway maps System 1 signals to AUTO_EXECUTE / ESCALATE / DENY (strictest wins)
  4. System 2: bounded LLM synthesis over cited facts only (skipped on DENY / deterministic-only actions)
  5. Independent citation critic (deterministic) - ungrounded output => DENY
  6. ESCALATE -> governed HITL queue | AUTO_EXECUTE -> HMAC action binding H(A)
  7. Execution later re-hashes the payload: H(A) == H(B) or it is rejected
  8. Memory (short/long-term, OCC), FinOps unit economics, hash-chained audit, OpenTelemetry-style spans
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime
from typing import Any, Callable

from core.binding import ActionBinder, BindingError, hash_payload
from connectors.duties import CURATED as CURATED_DUTIES
from connectors.duties import DutyTable
from core.occ import VersionedStateStore
from workflow.clinical_validation import ValidationService
from core.critic.citation_critic import CitationCritic
from core.finops.circuit_breaker import CircuitBreakerTripped, RequestBreaker
from core.finops.meter import FinOpsMeter, RequestRecord
from core.govops.policy_gateway import PolicyGateway, ToolDenied, ToolRunner
from core.govops.telemetry import AuditLog, Tracer
from core.hitl.escalation_queue import EscalationQueue
from core.hitl.readiness import ReadinessInputs, ReadinessReport, evaluate_readiness
from core.models import (
    ActionBinding, ControlPlaneResult, CriticReport, Disposition, DispositionEnvelope, Intent, System1Result, strictest, utcnow,
)
from core.routing.dual_brain import DualBrainRouter
from core.routing.llm_gateway import LLMError, LLMGateway, LLMResponse, estimate_tokens
from core.safety.guards import redact_phi
from core.settings import Settings
from domains.base import Services
from domains.loader import DomainRegistry
from knowledge_graph.base import GraphStore
from knowledge_graph.seed import build_demo_graph
from memory.context_builder import build_prompt
from memory.long_term_memory import LongTermMemory
from memory.short_term_memory import ShortTermMemory
from ontology.semantic_resolver import SemanticResolver

log = logging.getLogger("control_plane")
DEFAULT_SECRET = "dev-only-change-me"


class _Run:
    """Mutable per-request state."""

    def __init__(self) -> None:
        self.dispositions: list[Disposition] = []
        self.reasons: list[str] = []
        self.policies: list[str] = []
        self.s1: System1Result | None = None
        self.draft: str | None = None
        self.critic: CriticReport | None = None
        self.llm: LLMResponse | None = None
        self.route: dict[str, Any] = {}

    def add(self, d: Disposition, reasons: list[str], policies: list[str]) -> None:
        self.dispositions.append(d)
        self.reasons += reasons
        self.policies += policies

    @property
    def disposition(self) -> Disposition:
        return strictest(*self.dispositions)


class ControlPlane:
    def __init__(
        self, *, settings: Settings, graph: GraphStore, resolver: SemanticResolver, registry: DomainRegistry, gateway: LLMGateway,
        ltm: LongTermMemory, stm: ShortTermMemory, binder: ActionBinder, tracer: Tracer, audit: AuditLog, meter: FinOpsMeter,
        queue: EscalationQueue, today: Callable[[], date] = date.today,
    ) -> None:
        self.settings, self.graph, self.resolver, self.registry, self.gateway = settings, graph, resolver, registry, gateway
        self.ltm, self.stm, self.binder, self.tracer, self.audit = ltm, stm, binder, tracer, audit
        self.meter, self.queue, self._today = meter, queue, today
        self.attestations: dict[str, bool] = {
            "intended_use_documented": True, "human_oversight_defined": True,
            "change_control_in_place": False, "clinical_validation_signed_off": False, "data_licences_recorded": False,
        }
        self.critic_bypass_count = 0
        self.duties: DutyTable | None = None
        self.validation: Any = None

    # ------------------------------------------------------------------ build
    @classmethod
    def build(
        cls, settings: Settings | None = None, *, graph: GraphStore | None = None, gateway: LLMGateway | None = None,
        queue: EscalationQueue | None = None, today: Callable[[], date] = date.today, domains_dir: Any = None,
    ) -> "ControlPlane":
        s = settings or Settings()
        resolver: SemanticResolver
        rx_path, dev_path = s.ontology_paths()
        if s.live and rx_path.exists() and dev_path.exists():
            resolver = SemanticResolver(rxnorm_path=rx_path, devices_path=dev_path)  # real ingested drugs and devices
        else:
            resolver = SemanticResolver()
        if graph is None:
            if s.graph_backend == "cosmos":
                from knowledge_graph.cosmos_graph_engine import CosmosGraphEngine

                graph = CosmosGraphEngine(endpoint=s.cosmos_endpoint, key=s.cosmos_key, database=s.cosmos_database, container=s.cosmos_container,
                                          gremlin_endpoint=s.cosmos_gremlin_endpoint, gremlin_key=s.cosmos_gremlin_key)
            elif s.graph_backend == "sqlite" or s.live:
                from knowledge_graph.sqlite_graph_engine import SQLiteGraphEngine

                graph = SQLiteGraphEngine(s.graph_path())
            else:
                graph = build_demo_graph(resolver)
        audit_path = s.audit_log_path or (str(s.data_path("audit.jsonl")) if s.live else "")
        audit = AuditLog(audit_path or None)
        registry = DomainRegistry.load_all(domains_dir) if domains_dir else DomainRegistry.load_all()
        state = VersionedStateStore(s.data_path("state.json")) if s.live else None
        ltm_path = s.long_term_memory_path or (str(s.data_path("long_term_memory.json")) if s.live else "")
        cp = cls(
            settings=s, graph=graph, resolver=resolver, registry=registry, gateway=gateway or LLMGateway.from_settings(s),
            ltm=LongTermMemory(ltm_path or None), stm=ShortTermMemory(), binder=ActionBinder(s.binding_secret),
            tracer=Tracer(audit), audit=audit, meter=FinOpsMeter(),
            queue=queue or EscalationQueue(min_review_seconds=s.hitl_min_review_seconds, store=state), today=today,
        )
        if s.live:
            cp.duties = DutyTable.load(CURATED_DUTIES, s.data_path("duties.csv"))
        cp.validation = ValidationService(cp, VersionedStateStore(s.data_path("validation.json")) if s.live else None,
                                          min_cases=s.validation_min_cases, min_review_seconds=s.validation_min_review_seconds)
        return cp

    def isolated_probe(self) -> "ControlPlane":
        """A control plane sharing this one's (read-only) reference graph, resolver and duties but with in-memory audit/queue/memory."""
        probe = ControlPlane.build(Settings(hitl_min_review_seconds=0.0), graph=self.graph, today=self._today)
        probe.resolver, probe.duties = self.resolver, self.duties
        probe.settings = probe.settings.model_copy(update={"data_mode": self.settings.data_mode})
        return probe

    # --------------------------------------------------------- live data hooks
    def reload_reference_data(self) -> None:
        """Pick up newly ingested vocabularies and duty tables without a restart."""
        rx_path, dev_path = self.settings.ontology_paths()
        if self.settings.live and rx_path.exists() and dev_path.exists():
            self.resolver = SemanticResolver(rxnorm_path=rx_path, devices_path=dev_path)
        if self.settings.live:
            self.duties = DutyTable.load(CURATED_DUTIES, self.settings.data_path("duties.csv"))

    def data_status(self) -> dict[str, Any]:
        import json as _json

        stats = getattr(self.graph, "stats", lambda: {})()
        prov_path = self.settings.data_path("provenance.json")
        prov = _json.loads(prov_path.read_text(encoding="utf-8")).get("sources", {}) if prov_path.exists() else {}
        return {
            "mode": self.settings.data_mode, "graph_backend": type(self.graph).__name__, "graph": stats,
            "reference_data_loaded": stats.get("v:Ingredient", 0) > 0 and self.settings.live,
            "synthetic_data": not self.settings.live, "provenance": prov,
            "non_commercial_sources": [k for k, v in prov.items() if v.get("commercial_use_ok") is False and v.get("status") == "ok"],
        }

    # ----------------------------------------------------------------- handle
    def handle(self, intent: Intent) -> ControlPlaneResult:
        t0 = time.perf_counter()
        intent = intent.model_copy(update={"as_of": intent.as_of or self._today()})
        trace_id = self.tracer.new_trace_id()
        intent_hash = hash_payload(intent.model_dump(mode="json", exclude={"intent_id"}))
        run = _Run()
        if intent.domain not in self.registry:
            run.add(Disposition.DENY, [f"UNKNOWN_DOMAIN: '{intent.domain}' (available: {', '.join(self.registry.names())})"], ["GOV-DOMAIN"])
            return self._result(intent, trace_id, intent_hash, run, None, t0)
        dom = self.registry.get(intent.domain)
        breaker = RequestBreaker(dom.config.finops_limits)
        with self.tracer.span("control_plane.handle", trace_id, tenant_id=intent.tenant_id, domain=intent.domain, action=intent.action) as root:
            try:
                self._run(intent, dom, breaker, trace_id, root.span_id, run)
            except CircuitBreakerTripped as exc:
                run.add(Disposition.DENY, [f"CIRCUIT_BREAKER_{exc.kind}: {exc.detail}"], ["FINOPS-BREAKER"])
            except ToolDenied as exc:
                run.add(Disposition.DENY, [f"TOOL_DENIED: {exc}"], ["GOV-TOOL-ALLOWLIST"])
            except LLMError as exc:
                run.add(Disposition.DENY, [f"LLM_UNAVAILABLE: {exc} (fail-closed)"], ["GOV-FAIL-CLOSED"])
            except Exception as exc:  # noqa: BLE001 - fail closed on ANY unexpected error
                log.exception("control plane internal error")
                run.add(Disposition.DENY, [f"INTERNAL_ERROR: {type(exc).__name__}: {exc} (fail-closed)"], ["GOV-FAIL-CLOSED"])
            root.attributes["disposition"] = run.disposition.value
        return self._result(intent, trace_id, intent_hash, run, (dom, breaker), t0)

    # ------------------------------------------------------------------ steps
    def _run(self, intent: Intent, dom: Any, breaker: RequestBreaker, trace_id: str, root_id: str, run: _Run) -> None:
        cfg = dom.config
        gateway_policy = PolicyGateway(cfg)
        as_of = intent.as_of or self._today()

        with self.tracer.span("govops.precheck", trace_id, root_id) as sp:
            pre = gateway_policy.precheck(intent)
            sp.attributes["disposition"] = pre.disposition.value
        run.add(pre.disposition, pre.reasons, pre.policies)
        if pre.disposition == Disposition.DENY:
            return

        tools = ToolRunner(cfg.allowed_tools, breaker, self.tracer, trace_id, root_id)
        svc = Services(graph=self.graph, resolver=self.resolver, tools=tools, config=cfg, tenant_id=intent.tenant_id,
                       as_of=as_of, ltm=self.ltm, stm=self.stm, duties=self.duties)
        with self.tracer.span("system1", trace_id, root_id) as sp:
            s1: System1Result = dom.handler.system1(intent, svc)
            sp.attributes.update(facts=len(s1.facts), signals=[s.code for s in s1.signals], tool_calls=tools.calls)
        run.s1 = s1

        with self.tracer.span("policy.evaluate", trace_id, root_id) as sp:
            decision = gateway_policy.evaluate(s1.signals)
            sp.attributes["disposition"] = decision.disposition.value
        run.add(decision.disposition, decision.reasons, decision.policies)
        if run.disposition == Disposition.DENY:
            run.route = {"use_system2": False, "reason": "DENY decided by System 1/policy - no LLM spend"}
            return

        router = DualBrainRouter(cfg)
        route = router.decide(intent, s1, run.disposition)
        run.route = route.model_dump()
        if not s1.facts:
            run.add(Disposition.DENY, ["NO_GROUNDED_FACTS: System 1 produced nothing to synthesise"], ["GOV-FAIL-CLOSED"])
            return

        if route.use_system2:
            ltm_policies = [r.content for r in self.ltm.query(intent.tenant_id, as_of, jurisdiction=intent.jurisdiction,
                                                             memory_types=["tenant_policy"], limit=5)]
            session = self.stm.summary(intent.session_id, intent.tenant_id) if intent.session_id else ""
            question, _ = redact_phi(intent.query)
            parts = build_prompt(persona=cfg.prompt.persona, instructions=cfg.prompt.instructions, tenant_policies=ltm_policies,
                                 session_summary=session, facts=s1.facts, question=question)
            pre_tokens = estimate_tokens(parts.render())
            if pre_tokens > breaker.limits.max_total_tokens:
                raise CircuitBreakerTripped("TOKEN_BUDGET", f"prompt ~{pre_tokens} tokens exceeds {breaker.limits.max_total_tokens}")
            with self.tracer.span("system2.llm", trace_id, root_id, provider=self.gateway.provider.name) as sp:
                resp: LLMResponse | None = None
                for attempt in range(2):
                    breaker.step("llm")
                    try:
                        resp = self.gateway.complete(parts)
                        break
                    except LLMError:
                        breaker.retry("llm")
                        if attempt == 1:
                            raise
                assert resp is not None
                breaker.add_usage(resp.prompt_tokens + resp.completion_tokens, resp.reference_cost_usd)
                sp.attributes.update(model=resp.model, tokens=resp.prompt_tokens + resp.completion_tokens, fallback=resp.fallback_used,
                                     prefix_hash=parts.prefix_hash())
            run.llm, run.draft = resp, resp.text
        else:
            run.draft = router.render_deterministic(s1.facts)

        with self.tracer.span("critic", trace_id, root_id) as sp:
            critic = CitationCritic(self.graph, self.resolver, cfg.grounding)
            report = critic.review(run.draft or "", s1, intent.tenant_id, as_of)
            sp.attributes.update(passed=report.passed, issues=len(report.issues))
        run.critic = report
        if not report.passed:
            run.draft = None
            run.add(Disposition.DENY, [f"CRITIC_FAILED_CLOSED: {i}" for i in report.issues[:6]], ["CRITIC-GROUNDING"])

    # --------------------------------------------------------------- finalize
    def _result(self, intent: Intent, trace_id: str, intent_hash: str, run: _Run, ctx: tuple[Any, RequestBreaker] | None, t0: float) -> ControlPlaneResult:
        disposition = run.disposition
        reasons = run.reasons or ["All deterministic checks passed; answer is fully grounded and critic-verified"]
        envelope = DispositionEnvelope(
            trace_id=trace_id, tenant_id=intent.tenant_id, domain=intent.domain, action=intent.action, disposition=disposition,
            reasons=reasons, matched_policies=list(dict.fromkeys(run.policies)), intent_hash=intent_hash,
        )
        s1 = run.s1
        answer: str | None = None
        binding: ActionBinding | None = None
        esc_id: str | None = None
        payload: dict[str, Any] | None = None

        if ctx is not None and disposition != Disposition.DENY and run.draft:
            cfg = ctx[0].config
            answer = run.draft
            note = (cfg.prompt.disclaimer_live if self.settings.live and cfg.prompt.disclaimer_live else cfg.prompt.disclaimer).strip()
            answer += ("\n\n" + note) if note else ""
            payload = (s1.action_payload if s1 and s1.action_payload is not None else {"intent_hash": intent_hash})
            if disposition == Disposition.AUTO_EXECUTE:
                binding = self.binder.approve(intent.tenant_id, intent.domain, intent.action, payload)
            else:
                item = self.queue.enqueue(
                    tenant_id=intent.tenant_id, domain=intent.domain, action=intent.action, reviewer_role=cfg.escalation.reviewer_role,
                    reasons=reasons, draft_answer=answer, payload=payload, intent_hash=intent_hash, requested_by=intent.actor,
                    sla_minutes=cfg.escalation.sla_minutes,
                )
                esc_id = item.item_id

        latency_ms = (time.perf_counter() - t0) * 1000
        finops = self._record_finops(intent, run, ctx, disposition, latency_ms)
        self.audit.append("disposition", {
            "trace_id": trace_id, "tenant_id": intent.tenant_id, "domain": intent.domain, "action": intent.action,
            "disposition": disposition.value, "reasons": reasons, "policies": envelope.matched_policies, "intent_hash": intent_hash,
            "binding_hash": binding.payload_hash if binding else None, "escalation_id": esc_id,
            "citations": [c.citation_id for c in (s1.citations if s1 else [])], "finops": finops,
        })
        self._remember(intent, disposition, answer, s1, trace_id)
        return ControlPlaneResult(
            envelope=envelope, answer=answer, facts=s1.facts if s1 else [], citations=s1.citations if s1 else [],
            signals=s1.signals if s1 else [], structured=s1.structured if s1 else {}, critic=run.critic, escalation_id=esc_id, binding=binding,
            action_payload=payload, finops=finops, llm=run.llm.model_dump() if run.llm else {}, route=run.route,
        )

    def _record_finops(self, intent: Intent, run: _Run, ctx: tuple[Any, RequestBreaker] | None, d: Disposition, latency_ms: float) -> dict[str, Any]:
        if ctx is None:
            return {}
        cfg, breaker = ctx[0].config, ctx[1]
        p = cfg.pricing
        llm = run.llm
        ref = llm.reference_cost_usd if llm else 0.0
        actual = llm.actual_cost_usd if llm else 0.0
        mins = p.minutes_saved(d)
        rec = RequestRecord(
            tenant_id=intent.tenant_id, use_case=cfg.name, action=intent.action, disposition=d, system2_used=llm is not None,
            prompt_tokens=llm.prompt_tokens if llm else 0, completion_tokens=llm.completion_tokens if llm else 0,
            inference_cost_usd=ref if self.settings.finops_cost_basis == "reference" else actual, reference_cost_usd=ref,
            infra_cost_usd=p.infra_cost_per_request_usd, revenue_usd=p.revenue(d), minutes_saved=mins,
            labor_value_usd=mins / 60 * p.labor_cost_per_hour_usd, steps=breaker.steps, latency_ms=latency_ms,
        )
        self.meter.record(rec)
        return {
            "request_id": rec.request_id, "inference_cost_usd": round(rec.inference_cost_usd, 6), "actual_cost_usd": round(actual, 6),
            "infra_cost_usd": rec.infra_cost_usd, "revenue_usd": rec.revenue_usd, "minutes_saved": mins,
            "tokens": rec.prompt_tokens + rec.completion_tokens, "steps": breaker.steps, "latency_ms": round(latency_ms, 2),
            "gross_margin_pct": round(100 * (rec.revenue_usd - rec.cogs_usd) / rec.revenue_usd, 2) if rec.revenue_usd else None,
        }

    def _remember(self, intent: Intent, d: Disposition, answer: str | None, s1: System1Result | None, trace_id: str) -> None:
        try:
            path_ids = sorted({h.edge_id for c in (s1.citations if s1 else []) for h in c.hops})
            q, _ = redact_phi(intent.query)
            self.ltm.append_audit(intent.tenant_id, f"{intent.domain}/{intent.action} -> {d.value}: {q[:120]}",
                                  {"trace_id": trace_id, "disposition": d.value}, graph_path_ids=path_ids, jurisdiction=None, as_of=intent.as_of)
            if intent.session_id:
                self.stm.add_turn(intent.session_id, intent.tenant_id, "user", q)
                self.stm.add_turn(intent.session_id, intent.tenant_id, "assistant", (answer or f"[{d.value}]")[:400])
        except Exception:  # noqa: BLE001 - memory must never break a governed decision
            log.exception("memory write failed")

    # ------------------------------------------------------- bound execution
    def execute_bound(self, binding: ActionBinding, payload: dict[str, Any]) -> dict[str, Any]:
        """Execute a previously approved action. Verifies the signature AND H(A) == H(B) before any side effect."""
        try:
            h = self.binder.verify(binding, payload)
        except BindingError as exc:
            self.audit.append("execution_rejected", {"binding_id": binding.binding_id, "tenant_id": binding.tenant_id,
                                                      "domain": binding.domain, "action": binding.action, "reason": str(exc)})
            raise
        dom = self.registry.get(binding.domain)
        result = dom.handler.execute(payload)
        self.audit.append("executed", {"binding_id": binding.binding_id, "tenant_id": binding.tenant_id, "domain": binding.domain,
                                       "action": binding.action, "payload_hash": h})
        return result

    def resolve_escalation(self, item_id: str, reviewer_id: str, approve: bool, rationale: str, evidence_viewed: bool = True) -> dict[str, Any]:
        item = self.queue.decide(item_id, reviewer_id, approve, rationale, evidence_viewed)
        binding = None
        if approve:
            binding = self.binder.approve(item.tenant_id, item.domain, item.action, item.payload or {"intent_hash": item.intent_hash})
        self.audit.append("escalation_decided", {"item_id": item_id, "reviewer": reviewer_id, "approved": approve, "dwell_seconds": item.dwell_seconds,
                                                 "rationale_chars": len(rationale), "binding_hash": binding.payload_hash if binding else None})
        return {"item": item, "binding": binding}

    # --------------------------------------------------------------- readiness
    def tenant_isolation_probe(self) -> bool:
        vid = "local:hospital_a:nsaid_anticoag_protocol"
        return (self.graph.get_vertex(vid, "hospital_a") is not None
                and self.graph.get_vertex(vid, "some_other_tenant") is None)

    def readiness(self, golden: Any | None = None) -> ReadinessReport:
        totals = self.meter.totals()
        chain_ok, _ = self.audit.verify()
        flags = self.queue.anti_rubber_stamp_audit()
        inp = ReadinessInputs(
            golden_pass_rate=getattr(golden, "pass_rate", None), grounded_ratio=getattr(golden, "grounded_ratio", None),
            critic_bypass_count=self.critic_bypass_count,
            phi_redaction_enabled=self.settings.phi_redaction, tenant_isolation_verified=self.tenant_isolation_probe(),
            binding_secret_is_default=self.settings.binding_secret == DEFAULT_SECRET, api_auth_enabled=bool(self.settings.api_keys.strip()),
            audit_chain_valid=chain_ok, rubber_stamp_flags=len(flags), escalation_sla_breaches=len(self.queue.sla_breaches()),
            breakers_configured=all(self.registry.get(n).config.finops_limits.max_steps > 0 for n in self.registry.names()),
            gross_margin_pct=totals["gross_margin_pct"], avg_latency_ms=totals["avg_latency_ms"] if totals["requests"] else None,
            **{**self.attestations,
               "clinical_validation_signed_off": bool(self.validation and self.validation.is_signed_off()),
               "data_licences_recorded": self._licences_clear()},
        )
        return evaluate_readiness(inp)

    def _licences_clear(self) -> bool:
        """Provenance is recorded for live data and no loaded source is restricted to non-commercial use."""
        if not self.settings.live:
            return False
        st = self.data_status()
        return bool(st["provenance"]) and not st["non_commercial_sources"]
