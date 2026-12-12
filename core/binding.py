"""Intent intelligence & cryptographic action-binding: H(A) == H(B).

A = canonical hash of the approved intent/payload parameters at approval time.
B = canonical hash of the payload presented at execution time.
Execution proceeds only if the HMAC-signed binding verifies AND H(A) == H(B).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Callable

from core.models import ActionBinding, new_id, utcnow


class BindingError(Exception):
    pass


class BindingMismatchError(BindingError):
    """Payload drifted or was tampered with after approval (H(A) != H(B))."""


def _default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return format(o, "f")
    if isinstance(o, (date, datetime)):
        return o.isoformat()
    if isinstance(o, set):
        return sorted(o)
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    raise TypeError(f"not canonicalisable: {type(o)!r}")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=_default)


def hash_payload(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


class ActionBinder:
    def __init__(self, secret: str, ttl_seconds: int = 900, clock: Callable[[], datetime] = utcnow):
        if not secret:
            raise ValueError("binding secret must be non-empty")
        self._secret = secret.encode("utf-8")
        self._ttl = ttl_seconds
        self._clock = clock
        self._consumed: set[str] = set()
        self._lock = threading.Lock()

    def _sign(self, binding_id: str, tenant_id: str, domain: str, action: str, payload_hash: str, expires: str) -> str:
        msg = "|".join([binding_id, tenant_id, domain, action, payload_hash, expires]).encode("utf-8")
        return hmac.new(self._secret, msg, hashlib.sha256).hexdigest()

    def approve(self, tenant_id: str, domain: str, action: str, payload: Any) -> ActionBinding:
        issued = self._clock()
        expires = issued + timedelta(seconds=self._ttl)
        binding_id = new_id("bind")
        payload_hash = hash_payload(payload)
        sig = self._sign(binding_id, tenant_id, domain, action, payload_hash, expires.isoformat())
        return ActionBinding(
            binding_id=binding_id, tenant_id=tenant_id, domain=domain, action=action,
            payload_hash=payload_hash, issued_at=issued, expires_at=expires, signature=sig,
        )

    def verify(self, binding: ActionBinding, payload: Any, *, consume: bool = True) -> str:
        expected = self._sign(
            binding.binding_id, binding.tenant_id, binding.domain, binding.action,
            binding.payload_hash, binding.expires_at.isoformat(),
        )
        if not hmac.compare_digest(expected, binding.signature):
            raise BindingError("binding signature invalid (binding itself was altered)")
        if self._clock() > binding.expires_at:
            raise BindingError("binding expired")
        h_b = hash_payload(payload)
        if not hmac.compare_digest(binding.payload_hash, h_b):
            raise BindingMismatchError(
                f"H(A) != H(B): approved={binding.payload_hash[:12]}... presented={h_b[:12]}..."
            )
        if consume:
            with self._lock:
                if binding.binding_id in self._consumed:
                    raise BindingError("binding already consumed (replay rejected)")
                self._consumed.add(binding.binding_id)
        return h_b
