"""Smoke-test your LLM_PROVIDER configuration:  python -m demo.check_llm

Sends a tiny, synthetic, fully-cited prompt through the gateway and runs the real critic over the reply,
so you can see whether the chosen model follows the citation contract (not just whether the endpoint is reachable).
"""
from __future__ import annotations

import sys

from core.control_plane import ControlPlane
from core.models import Intent
from core.settings import load_settings


def main() -> int:
    s = load_settings()
    cp = ControlPlane.build(s)
    print(f"configured provider : {s.llm_provider}  (active: {cp.gateway.provider.name}, model: {cp.gateway.provider.model})")
    r = cp.handle(Intent(tenant_id="tenant_demo", domain="doctorbot", action="interaction_check", query="lisinopril with spironolactone"))
    llm = r.llm
    if not llm:
        print("System 2 was not invoked (unexpected for this query).")
        return 1
    print(f"provider used       : {llm['provider']} / {llm['model']}   fallback_used={llm['fallback_used']}   {llm['note']}")
    print(f"tokens              : {llm['prompt_tokens']} in / {llm['completion_tokens']} out   latency {llm['latency_ms']:.0f} ms")
    print(f"billed / reference  : ${llm['actual_cost_usd']:.6f} / ${llm['reference_cost_usd']:.6f}")
    print(f"disposition         : {r.disposition.value}   critic passed: {r.critic.passed if r.critic else None}")
    for issue in (r.critic.issues if r.critic else [])[:5]:
        print(f"  critic: {issue}")
    if r.critic and not r.critic.passed:
        print("The model did not follow the citation contract - try a larger / instruction-tuned model.")
    return 0 if (r.critic and r.critic.passed) else 2


if __name__ == "__main__":
    sys.exit(main())
