from datetime import date, datetime, timedelta, timezone

import pytest

from core.occ import StaleWriteError, VersionedStateStore
from memory.context_builder import build_prompt
from memory.long_term_memory import LongTermMemory
from memory.models import LongTermMemoryRecord
from memory.short_term_memory import ShortTermMemory


def test_occ_rejects_stale_write_and_retries_update():
    s = VersionedStateStore()
    s.create("k", {"n": 0})
    s.put("k", {"n": 1}, 1)
    with pytest.raises(StaleWriteError):
        s.put("k", {"n": 99}, 1)
    assert s.update("k", lambda v: {"n": v["n"] + 1}).value["n"] == 2
    with pytest.raises(StaleWriteError):
        s.create("k", {})


def test_occ_persistence_roundtrip(tmp_path):
    p = tmp_path / "s.json"
    VersionedStateStore(p).create("k", {"a": 1})
    assert VersionedStateStore(p).get("k").value == {"a": 1}


def test_short_term_prunes_stale_tool_output_and_bounds_turns():
    stm = ShortTermMemory(max_turns=4, tool_output_max_age_turns=1)
    stm.add_turn("s", "t1", "user", "q")
    stm.add_turn("s", "t1", "tool", "BIG " * 100, tool_ref="graph#1")
    for i in range(4):
        stm.add_turn("s", "t1", "assistant", f"a{i}")
    st = stm.get("s", "t1")
    assert len(st.turns) == 4
    assert st.working_state["dropped_turns"] >= 1
    assert "graph#1" in st.pruned_tool_refs


def test_short_term_scratchpad_bounded_and_working_state_occ():
    stm = ShortTermMemory(scratchpad_max_chars=50)
    stm.append_scratchpad("s", "t1", "x" * 200)
    assert len(stm.get("s", "t1").scratchpad) == 50
    v = stm.get("s", "t1").working_state_version
    stm.set_working_state("s", "t1", {"a": 1}, v)
    with pytest.raises(StaleWriteError):
        stm.set_working_state("s", "t1", {"b": 2}, v)


def test_short_term_tenant_isolation_and_ttl():
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    stm = ShortTermMemory(ttl_seconds=60, clock=lambda: now[0])
    stm.add_turn("s", "t1", "user", "hello")
    with pytest.raises(PermissionError):
        stm.get("s", "other")
    now[0] += timedelta(seconds=120)
    assert stm.get("s", "t1").turns == []


def test_long_term_hard_filters_tenant_expiry_jurisdiction():
    ltm = LongTermMemory()
    base = dict(memory_type="verified_fact", effective_date=date(2020, 1, 1))
    ltm.write(LongTermMemoryRecord(tenant_id="t1", content="metformin current label", **base))
    ltm.write(LongTermMemoryRecord(tenant_id="t1", content="metformin old label", expiry_date=date(2021, 1, 1), **base))
    ltm.write(LongTermMemoryRecord(tenant_id="t2", content="metformin other tenant", **base))
    ltm.write(LongTermMemoryRecord(tenant_id="t1", content="metformin eu circular", jurisdiction="EU_MDR", **base))
    got = [r.content for r in ltm.query("t1", date(2026, 1, 1), text="metformin")]
    assert got == ["metformin current label"]
    eu = [r.content for r in ltm.query("t1", date(2026, 1, 1), jurisdiction="EU_MDR", text="metformin")]
    assert "metformin eu circular" in eu and "metformin old label" not in eu


def test_long_term_occ_update():
    ltm = LongTermMemory()
    rec = ltm.write(LongTermMemoryRecord(tenant_id="t1", memory_type="tenant_policy", content="policy v1"))
    ltm.update(rec.record_id, lambda r: r.model_copy(update={"content": "policy v2"}), rec.occ_version)
    with pytest.raises(StaleWriteError):
        ltm.update(rec.record_id, lambda r: r, rec.occ_version)
    assert ltm.get(rec.record_id).content == "policy v2"


def test_static_first_prompt_prefix_is_stable_across_requests():
    kw = dict(persona="p", instructions=["i"], tenant_policies=[], session_summary="")
    a = build_prompt(facts=[], question="q1", **kw)
    b = build_prompt(facts=[], question="a totally different question", **kw)
    assert a.prefix_hash() == b.prefix_hash()
    text = b.render()
    assert text.index("RULES") < text.index("FACTS_JSON") < text.index("USER_QUESTION")
