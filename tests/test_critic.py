from datetime import date

import pytest

from core.critic.citation_critic import CitationCritic
from core.models import Citation, Disposition, Fact, Intent, PathHop, System1Result
from domains.loader import GroundingCfg

AS_OF = date(2026, 6, 1)


@pytest.fixture
def s1_and_critic(cp, graph, resolver):
    r = cp.handle(Intent(tenant_id="t1", domain="doctorbot", action="interaction_check", query="warfarin and aspirin", as_of=AS_OF))
    s1 = System1Result(facts=r.facts, citations=r.citations)
    return s1, CitationCritic(graph, resolver, GroundingCfg())


def fact_line(s1, i=0):
    f = s1.facts[i]
    return f"- {f.text} " + "".join(f"[{c}]" for c in f.citation_ids)


def test_faithful_restatement_passes(s1_and_critic):
    s1, critic = s1_and_critic
    rep = critic.review("\n".join(fact_line(s1, i) for i in range(len(s1.facts))), s1, "t1", AS_OF)
    assert rep.passed and rep.grounded_ratio == 1.0


@pytest.mark.parametrize("answer,code", [
    ("- Warfarin and aspirin are fine together.", "UNCITED_CLAIM"),
    ("- Warfarin and aspirin are fine together. [C99]", "UNKNOWN_CITATION"),
    ("INSUFFICIENT_GROUNDING", "NO_GROUNDED_CLAIMS"),
    ("", "NO_GROUNDED_CLAIMS"),
])
def test_critic_rejects_uncited_unknown_or_empty(s1_and_critic, answer, code):
    s1, critic = s1_and_critic
    rep = critic.review(answer, s1, "t1", AS_OF)
    assert not rep.passed and any(code in i for i in rep.issues)


def test_critic_rejects_invented_numbers_and_entities(s1_and_critic):
    s1, critic = s1_and_critic
    cid = s1.facts[-1].citation_ids[0]
    num = critic.review(f"- Warfarin plus aspirin: Major interaction; give 7.5 mg daily [{cid}]", s1, "t1", AS_OF)
    assert any("NUMERIC_UNGROUNDED" in i for i in num.issues)
    ent = critic.review(f"- Apixaban is a safer alternative to aspirin [{cid}]", s1, "t1", AS_OF)
    assert any("ENTITY_UNGROUNDED" in i for i in ent.issues)
    unknown = critic.review(f"- Zorvexamab is a safer alternative [{cid}]", s1, "t1", AS_OF)
    assert any("ENTITY_UNKNOWN" in i for i in unknown.issues)


def test_critic_rejects_forged_and_vector_only_and_stale_citations(s1_and_critic):
    s1, critic = s1_and_critic
    forged = Citation(citation_id="C50", hops=[PathHop(edge_id="INTERACTS_WITH:ing:warfarin->ing:nothing", source_id="ing:warfarin",
                                                      label="INTERACTS_WITH", target_id="ing:nothing")])
    mismatch = Citation(citation_id="C52", hops=[PathHop(edge_id="INTERACTS_WITH:ing:warfarin->ing:ibuprofen", source_id="ing:warfarin",
                                                        label="INTERACTS_WITH", target_id="ing:nothing")])
    vec = Citation(citation_id="C51", kind="vector", anchor_vertex_id="ing:warfarin")
    bad = System1Result(facts=[Fact(fact_id="F1", text="Warfarin interacts.", citation_ids=["C50", "C51", "C52"])], citations=[forged, vec, mismatch])
    rep = critic.review("- Warfarin interacts. [C50][C51][C52]", bad, "t1", AS_OF)
    assert any("UNSUPPORTED_GRAPH_HOP" in i for i in rep.issues) and any("UNSUPPORTED_VECTOR_HOP" in i for i in rep.issues)
    assert any("EDGE_MISMATCH" in i for i in rep.issues)
    stale = critic.review(fact_line(s1, 0), s1, "t1", date(2000, 1, 1))
    assert any("STALE" in i for i in stale.issues)


def test_critic_is_tenant_scoped(cp, graph, resolver):
    r = cp.handle(Intent(tenant_id="hospital_a", domain="doctorbot", action="interaction_check", query="lisinopril with ibuprofen", as_of=AS_OF))
    s1 = System1Result(facts=r.facts, citations=r.citations)
    critic = CitationCritic(graph, resolver, GroundingCfg())
    ok = "\n".join(f"- {f.text} " + "".join(f"[{c}]" for c in f.citation_ids) for f in s1.facts)
    assert critic.review(ok, s1, "hospital_a", AS_OF).passed
    assert not critic.review(ok, s1, "hospital_b", AS_OF).passed   # private-partition edge is invisible to another tenant


def test_hallucinating_or_uncited_model_is_denied_end_to_end():
    from core.evaluation import critic_bypass_probe

    assert critic_bypass_probe() == 0
