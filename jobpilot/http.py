"""HTTP with retries. Transient failures (timeouts, connection resets, 429, 5xx) are retried
with exponential backoff, honouring Retry-After. Permanent ones (404, 401, bad JSON) fail fast
with a FetchError that names the cause, so a broken board is reported, not retried forever."""

from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger(__name__)
UA = {"User-Agent": "jobpilot/0.2 (personal job search)"}
RETRY_STATUS = {429, 500, 502, 503, 504}


class FetchError(Exception):
    def __init__(self, url: str, reason: str, transient: bool = False):
        super().__init__(f"{reason} ({url})")
        self.url, self.reason, self.transient = url, reason, transient


def get_json(
    url: str,
    *,
    params: dict | None = None,
    timeout: float = 25,
    retries: int = 3,
    backoff: float = 1.5,
    session: requests.Session | None = None,
    sleep=time.sleep,
):
    http = session or requests
    last: FetchError | None = None
    for attempt in range(retries + 1):
        try:
            r = http.get(url, params=params, headers=UA, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as e:
            last = FetchError(url, f"network: {type(e).__name__}", transient=True)
        else:
            if r.status_code in RETRY_STATUS:
                last = FetchError(url, f"HTTP {r.status_code}", transient=True)
                ra = r.headers.get("Retry-After", "")
                if ra.isdigit() and attempt < retries:
                    sleep(min(int(ra), 30))
                    continue
            elif r.status_code >= 400:
                raise FetchError(url, f"HTTP {r.status_code}")
            else:
                try:
                    return r.json()
                except ValueError:
                    raise FetchError(url, "response is not JSON")
        if attempt < retries:
            sleep(backoff * (2**attempt))
    if last is None:  # unreachable unless retries < 0
        raise FetchError(url, "no request attempted")
    raise last
