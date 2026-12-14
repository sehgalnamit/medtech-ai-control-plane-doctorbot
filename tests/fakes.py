"""Offline fake of the public APIs, replaying trimmed REAL responses captured by tests/fixtures/make_fixtures.py."""
from __future__ import annotations

import json
from pathlib import Path

import httpx

from ingest.http import HttpClient

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "real_samples.json").read_text(encoding="utf-8"))


def _handler(request: httpx.Request) -> httpx.Response:
    base = f"{request.url.scheme}://{request.url.host}{request.url.path}"
    q = dict(request.url.params)
    for fx in FIXTURES:
        if fx["url"] == base and {k: str(v) for k, v in (fx["params"] or {}).items()} == q:
            return httpx.Response(200, json=fx["body"], request=request)
    return httpx.Response(404, json={"error": "not in fixtures"}, request=request)


def fake_client(cache_dir=None, **kw) -> HttpClient:
    return HttpClient(cache_dir, delay=0, transport=httpx.MockTransport(_handler), sleep=lambda s: None, **kw)


DDINTER_CSV = """DDInterID_A,Drug_A,DDInterID_B,Drug_B,Level
DDInter1,Warfarin,DDInter2,Aspirin,Major
DDInter2,Aspirin,DDInter3,Metformin,Minor
DDInter4,Warfarin,DDInter3,Metformin,Unknown
DDInter5,Warfarin,DDInter9,Totallyunknowndrug,Major
"""
