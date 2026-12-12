from core.evaluation import critic_bypass_probe, run_golden
from domains.golden_cases import default_golden_cases


def test_golden_set_passes_fully_and_is_fully_grounded(cp):
    rep = run_golden(cp, default_golden_cases())
    assert rep.failures == [], [(f.name, f.problems) for f in rep.failures]
    assert rep.pass_rate == 1.0 and rep.grounded_ratio == 1.0
    assert critic_bypass_probe() == 0


def test_c_suite_demo_runs_end_to_end(capsys):
    from demo.c_suite_showcase import main

    assert main(["--no-color"]) == 0
    out = capsys.readouterr().out
    for marker in ("STEP 1", "STEP 8", "rubber-stamp attempt REJECTED", "TAMPER", "stale write REJECTED", "NOT release-ready", "audit hash-chain"):
        assert marker in out
