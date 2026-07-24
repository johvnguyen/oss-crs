#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Pacing proxy: thin reverse-proxy in front of LiteLLM.

CRS containers point OSS_CRS_LLM_API_URL at this service instead of LiteLLM
directly (see docs/design/oss-crs-overview-diagram-with-rate-limiter.md).
Every request is forwarded unmodified to LiteLLM's real internal address,
after two independent, pure delay calculations are applied per CRS API key:

  1. pacer.TokenBucket        - paces requests/min (burst control)
  2. soft_limit.soft_limit_delay - graduated slowdown as spend nears budget

LiteLLM's own dollar-budget hard cutoff is untouched and remains the final
backstop -- this proxy only adds a softer curve in front of it. Spend is read
via the same /key/info call oss-crs-infra/litellm-key-gen/main.py already
makes, cached per key for PACING_PROXY_SPEND_CACHE_SEC to avoid hitting
LiteLLM on every single forwarded request.

This layer is intentionally dumb: all the actual logic lives in pacer.py and
soft_limit.py, both independently unit-tested with no server involved.
"""
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

from pacer import TokenBucket
from soft_limit import soft_limit_delay


def _read_secret(path: str) -> str | None:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


LITELLM_API_URL = os.getenv("LITELLM_API_URL", "http://litellm.oss-crs:4000").rstrip("/")
LITELLM_MASTER_KEY = _read_secret(
    os.getenv("LITELLM_MASTER_KEY_FILE", "/run/secrets/litellm_master_key")
)
LISTEN_PORT = int(os.getenv("PACING_PROXY_LISTEN_PORT", "4000"))
RATE_PER_MIN = float(os.getenv("PACING_PROXY_RATE_PER_MIN", "60"))
BURST_CAPACITY = float(os.getenv("PACING_PROXY_BURST_CAPACITY", "5"))
SOFT_THRESHOLD = float(os.getenv("PACING_PROXY_SOFT_THRESHOLD", "0.8"))
MAX_DELAY_SEC = float(os.getenv("PACING_PROXY_MAX_DELAY_SEC", "30"))
SPEND_CACHE_SEC = float(os.getenv("PACING_PROXY_SPEND_CACHE_SEC", "2"))


def fetch_key_info(api_key: str) -> tuple[float, float]:
    """Same /key/info call litellm-key-gen/main.py's get_key_spend makes, plus max_budget."""
    if not LITELLM_MASTER_KEY:
        return 0.0, 0.0
    try:
        response = requests.get(
            f"{LITELLM_API_URL}/key/info",
            headers={"Authorization": f"Bearer {LITELLM_MASTER_KEY}"},
            params={"key": api_key},
            timeout=10,
        )
        response.raise_for_status()
        data = response.json()
        info = data.get("info") or data
        spend = float(info.get("spend") or 0.0)
        budget = float(info.get("max_budget") or 0.0)
        return spend, budget
    except (requests.exceptions.RequestException, ValueError) as e:
        print(f"[pacing-proxy] failed to fetch /key/info: {e}")
        return 0.0, 0.0


class KeyState:
    """Per-API-key pacer + cached spend. Scoping state per key (per-CRS) matches
    how LiteLLM's own budgets are already scoped, so one CRS can't throttle another."""

    def __init__(self):
        self.bucket = TokenBucket(rate_per_sec=RATE_PER_MIN / 60.0, capacity=BURST_CAPACITY)
        self._spend_lock = threading.Lock()
        self._spend = 0.0
        self._budget = 0.0
        self._checked_at = 0.0

    def spend_fraction(self, api_key: str) -> tuple[float, float]:
        with self._spend_lock:
            now = time.monotonic()
            if now - self._checked_at >= SPEND_CACHE_SEC:
                self._spend, self._budget = fetch_key_info(api_key)
                self._checked_at = now
            return self._spend, self._budget


_KEY_STATES: dict[str, KeyState] = {}
_KEY_STATES_LOCK = threading.Lock()


def state_for(api_key: str) -> KeyState:
    with _KEY_STATES_LOCK:
        state = _KEY_STATES.get(api_key)
        if state is None:
            state = KeyState()
            _KEY_STATES[api_key] = state
        return state


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _extract_api_key(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return None

    def _forward(self, method: str):
        api_key = self._extract_api_key()
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None

        if api_key:
            state = state_for(api_key)
            pace_delay = state.bucket.acquire()
            spend, budget = state.spend_fraction(api_key)
            soft_delay = soft_limit_delay(spend, budget, SOFT_THRESHOLD, MAX_DELAY_SEC)
            if soft_delay > 0:
                time.sleep(soft_delay)
            if pace_delay or soft_delay:
                print(
                    f"[pacing-proxy] key=...{api_key[-6:]} pace_delay={pace_delay:.3f}s "
                    f"soft_delay={soft_delay:.3f}s spend={spend:.4f} budget={budget:.4f}",
                    flush=True,
                )

        try:
            upstream = requests.request(
                method,
                f"{LITELLM_API_URL}{self.path}",
                headers={k: v for k, v in self.headers.items() if k.lower() != "host"},
                data=body,
                timeout=120,
            )
        except requests.exceptions.RequestException as e:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(f"pacing-proxy: upstream error: {e}".encode())
            return

        self.send_response(upstream.status_code)
        for k, v in upstream.headers.items():
            if k.lower() in ("content-length", "transfer-encoding", "connection"):
                continue
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(upstream.content)))
        self.end_headers()
        self.wfile.write(upstream.content)

    def do_GET(self):
        if self.path == "/healthz":
            # Liveness only -- doesn't touch pacer/spend state or the upstream,
            # so compose healthchecks don't depend on LiteLLM already being up.
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._forward("GET")

    def do_POST(self):
        self._forward("POST")

    def do_PUT(self):
        self._forward("PUT")

    def do_DELETE(self):
        self._forward("DELETE")

    def log_message(self, fmt, *args):
        pass  # explicit prints above replace the default per-request access log


def main():
    server = ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), ProxyHandler)
    print(
        f"[pacing-proxy] listening on :{LISTEN_PORT}, forwarding to {LITELLM_API_URL} "
        f"(rate={RATE_PER_MIN}/min burst={BURST_CAPACITY} threshold={SOFT_THRESHOLD} "
        f"max_delay={MAX_DELAY_SEC}s)",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
