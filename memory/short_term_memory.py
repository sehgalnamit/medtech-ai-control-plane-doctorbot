"""Short-term memory: session turn buffer, bounded scratchpad, versioned working state, stale tool-output pruning."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable

from core.models import utcnow
from core.occ import StaleWriteError, VersionedStateStore
from memory.models import ConversationTurn, ShortTermSessionState


class ShortTermMemory:
    def __init__(
        self, store: VersionedStateStore | None = None, *, max_turns: int = 12,
        scratchpad_max_chars: int = 1500, tool_output_max_age_turns: int = 2,
        ttl_seconds: int = 1800, clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self._store = store or VersionedStateStore()
        self.max_turns = max_turns
        self.scratchpad_max_chars = scratchpad_max_chars
        self.tool_max_age = tool_output_max_age_turns
        self.ttl = ttl_seconds
        self._clock = clock

    @staticmethod
    def _key(session_id: str) -> str:
        return f"stm:{session_id}"

    def _materialise(self, rec: Any, session_id: str, tenant_id: str) -> ShortTermSessionState:
        now = self._clock()
        if rec is None:
            return ShortTermSessionState(session_id=session_id, tenant_id=tenant_id, ttl_seconds=self.ttl, created_at=now, updated_at=now)
        state = ShortTermSessionState.model_validate(rec.value)
        if state.tenant_id != tenant_id:
            raise PermissionError("session belongs to a different tenant")
        if now - state.updated_at > timedelta(seconds=state.ttl_seconds):  # expired: start clean, keep nothing stale
            return ShortTermSessionState(session_id=session_id, tenant_id=tenant_id, ttl_seconds=self.ttl,
                                         working_state_version=state.working_state_version + 1, created_at=now, updated_at=now)
        return state

    def _mutate(self, session_id: str, tenant_id: str, fn: Callable[[ShortTermSessionState], None]) -> ShortTermSessionState:
        last: StaleWriteError | None = None
        for _ in range(3):
            rec = self._store.get(self._key(session_id))
            state = self._materialise(rec, session_id, tenant_id)
            fn(state)  # may raise (e.g. working-state OCC conflict) - never retried
            state.updated_at = self._clock()
            try:
                self._store.put(self._key(session_id), state.model_dump(mode="json"), rec.version if rec else 0)
                return state
            except StaleWriteError as exc:  # record-level race: re-read and retry
                last = exc
        assert last is not None
        raise last

    # ---- public API ---------------------------------------------------------
    def get(self, session_id: str, tenant_id: str) -> ShortTermSessionState:
        return self._materialise(self._store.get(self._key(session_id)), session_id, tenant_id)

    def add_turn(self, session_id: str, tenant_id: str, role: str, content: str, tool_ref: str | None = None) -> ShortTermSessionState:
        def fn(s: ShortTermSessionState) -> None:
            idx = (s.turns[-1].turn_index + 1) if s.turns else 0
            s.turns.append(ConversationTurn(role=role, content=content, tool_ref=tool_ref, turn_index=idx))  # type: ignore[arg-type]
            self._prune(s)

        return self._mutate(session_id, tenant_id, fn)

    def _prune(self, s: ShortTermSessionState) -> None:
        if not s.turns:
            return
        cur = s.turns[-1].turn_index
        for t in s.turns:
            if t.role == "tool" and t.tool_ref and cur - t.turn_index > self.tool_max_age and not t.content.startswith("[pruned"):
                t.content = f"[pruned tool output: {t.tool_ref}]"
                s.pruned_tool_refs.append(t.tool_ref)
        if len(s.turns) > self.max_turns:
            dropped = len(s.turns) - self.max_turns
            s.turns = s.turns[dropped:]
            s.working_state["dropped_turns"] = int(s.working_state.get("dropped_turns", 0)) + dropped

    def append_scratchpad(self, session_id: str, tenant_id: str, text: str) -> ShortTermSessionState:
        def fn(s: ShortTermSessionState) -> None:
            s.scratchpad = (s.scratchpad + "\n" + text).strip()[-self.scratchpad_max_chars :]

        return self._mutate(session_id, tenant_id, fn)

    def set_working_state(self, session_id: str, tenant_id: str, updates: dict[str, Any], expected_version: int) -> ShortTermSessionState:
        """Versioned write: raises StaleWriteError if another agent updated working state first."""
        def fn(s: ShortTermSessionState) -> None:
            if s.working_state_version != expected_version:
                raise StaleWriteError(f"stm:{s.session_id}:working_state", expected_version, s.working_state_version)
            s.working_state.update(updates)
            s.working_state_version += 1

        return self._mutate(session_id, tenant_id, fn)

    def summary(self, session_id: str, tenant_id: str) -> str:
        s = self.get(session_id, tenant_id)
        lines = [f"{t.role}: {t.content[:160]}" for t in s.turns[-6:]]
        if s.scratchpad:
            lines.append(f"scratchpad: {s.scratchpad[-300:]}")
        return "\n".join(lines)
