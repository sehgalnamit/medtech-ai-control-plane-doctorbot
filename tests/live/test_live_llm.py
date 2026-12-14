"""Opt-in tests with a REAL LLM endpoint.  Needs LLM_PROVIDER + credentials in .env/environment.

    RUN_LIVE_LLM=1 python -m pytest -m live_llm tests/live -s

The contract under test is NOT "the model is smart" but "an answer only escapes if it is grounded": every answer must pass the critic,
and a model that breaks the citation format is fail-closed (DENY), never accepted. LIVE_LLM_MIN_PASS (default 0.5) is the fraction of
answer-expected cases the model must complete in-contract.
"""
from __future__ import annotations

import os

import pytest

from core.control_plane import ControlPlane
from core.models import Disposition as D
from core.settings import load_settings
from domains.golden_cases import default_golden_cases

pytestmark = [pytest.mark.live_llm, pytest.mark.skipif(os.environ.get("RUN_LIVE_LLM") != "1", reason="set RUN_LIVE_LLM=1 (and configure LLM_PROVIDER)")]


@pytest.fixture(scope="module")
def cp():
    s = load_settings().model_copy(update={"data_mode": "demo", "graph_backend": "local", "llm_fallback_to_mock": False})
    c = ControlPlane.build(s)
    if c.gateway.provider.name == "mock":
        pytest.skip("LLM_PROVIDER is not configured for a real endpoint (see docs/free-llm-endpoints.md)")
    return c


def test_real_model_never_releases_an_ungrounded_answer(cp):
    from core.models import Intent

    answered = in_contract = 0
    for case in default_golden_cases():
        if case.domain != "doctorbot" or case.expect == D.DENY:
            continue
        r = cp.handle(Intent(tenant_id=case.tenant_id, domain=case.domain, action=case.action, query=case.query, params=case.params, as_of=case.as_of))
        used = r.llm.get("provider")
        if r.route.get("use_system2"):
            answered += 1
            assert used == cp.gateway.provider.name and not r.llm.get("fallback_used")
            if r.disposition != D.DENY:
                in_contract += 1
                assert r.critic and r.critic.passed and r.answer      # nothing ungrounded escaped
            else:
                assert r.answer is None and any("CRITIC" in x or "LLM" in x for x in r.envelope.reasons)
    assert answered >= 3
    ratio = in_contract / answered
    print(f"\nlive LLM {cp.gateway.provider.name}/{cp.gateway.provider.model}: {in_contract}/{answered} in-contract ({ratio:.0%})")
    assert ratio >= float(os.environ.get("LIVE_LLM_MIN_PASS", "0.5"))
