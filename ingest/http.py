"""Polite HTTP client: on-disk response cache, retries with backoff, rate limiting. Injectable transport for tests."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

import httpx

USER_AGENT = "medtech-ai-control-plane/0.2 (+https://github.com/sehgalnamit/medtech-ai-control-plane-doctorbot)"


class SourceUnavailable(Exception):
    """A public source could not be reached after retries."""


class HttpClient:
    def __init__(self, cache_dir: str | Path | None = None, *, delay: float = 0.2, timeout: float = 45.0, retries: int = 3,
                 transport: httpx.BaseTransport | None = None, refresh: bool = False, sleep=time.sleep):
        self.cache = Path(cache_dir) if cache_dir else None
        if self.cache:
            self.cache.mkdir(parents=True, exist_ok=True)
        self.delay, self.retries, self.refresh, self._sleep = delay, retries, refresh, sleep
        self._http = httpx.Client(timeout=timeout, transport=transport, headers={"User-Agent": USER_AGENT, "Accept": "application/json,text/csv,*/*"},
                                  follow_redirects=True)
        self._last = 0.0
        self.requests_made = 0
        self.cache_hits = 0

    def _key(self, url: str, params: dict[str, Any] | None) -> Path | None:
        if not self.cache:
            return None
        raw = url + "?" + json.dumps(params or {}, sort_keys=True)
        return self.cache / (hashlib.sha1(raw.encode()).hexdigest() + ".json")  # noqa: S324 - cache key only

    def get_text(self, url: str, params: dict[str, Any] | None = None, *, ok_404: bool = True) -> str | None:
        path = self._key(url, params)
        if path and path.exists() and not self.refresh:
            self.cache_hits += 1
            return json.loads(path.read_text(encoding="utf-8"))["body"]
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            wait = self.delay - (time.monotonic() - self._last)
            if wait > 0:
                self._sleep(wait)
            try:
                self._last = time.monotonic()
                self.requests_made += 1
                r = self._http.get(url, params=params)
                if r.status_code == 404 and ok_404:
                    body = None
                elif r.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(f"{r.status_code}", request=r.request, response=r)
                else:
                    r.raise_for_status()
                    body = r.text
                if path:
                    path.write_text(json.dumps({"url": url, "params": params, "body": body}), encoding="utf-8")
                return body
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                last = exc
                if attempt < self.retries:
                    self._sleep(min(2 ** attempt, 8))
        raise SourceUnavailable(f"{url}: {last}")

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any | None:
        body = self.get_text(url, params)
        return json.loads(body) if body else None

    def close(self) -> None:
        self._http.close()
