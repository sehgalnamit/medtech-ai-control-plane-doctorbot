from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from core.binding import ActionBinder, BindingError, BindingMismatchError, canonical_json, hash_payload


def test_hash_is_order_insensitive_and_decimal_stable():
    assert hash_payload({"a": 1, "b": Decimal("2.50")}) == hash_payload({"b": Decimal("2.50"), "a": 1})
    assert canonical_json({"p": Decimal("1.10")}) == '{"p":"1.10"}'


def test_h_a_equals_h_b_executes_once():
    b = ActionBinder("secret")
    payload = {"supplier": "s1", "unit_price": "24.90"}
    binding = b.approve("t1", "b2b", "generate_quote", payload)
    assert b.verify(binding, dict(payload)) == binding.payload_hash
    with pytest.raises(BindingError, match="already consumed"):
        b.verify(binding, payload)


def test_tampered_payload_is_rejected():
    b = ActionBinder("secret")
    binding = b.approve("t1", "b2b", "generate_quote", {"unit_price": "24.90"})
    with pytest.raises(BindingMismatchError):
        b.verify(binding, {"unit_price": "1.00"})


def test_forged_binding_and_expiry_rejected():
    now = [datetime(2026, 1, 1, tzinfo=timezone.utc)]
    b = ActionBinder("secret", ttl_seconds=60, clock=lambda: now[0])
    binding = b.approve("t1", "d", "a", {"x": 1})
    forged = binding.model_copy(update={"payload_hash": hash_payload({"x": 2})})
    with pytest.raises(BindingError, match="signature"):
        b.verify(forged, {"x": 2})
    now[0] += timedelta(seconds=61)
    with pytest.raises(BindingError, match="expired"):
        b.verify(binding, {"x": 1})


def test_different_secret_cannot_verify():
    binding = ActionBinder("secret-a").approve("t1", "d", "a", {"x": 1})
    with pytest.raises(BindingError):
        ActionBinder("secret-b").verify(binding, {"x": 1})
