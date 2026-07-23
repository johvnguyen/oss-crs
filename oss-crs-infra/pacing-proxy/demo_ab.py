#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Standalone A/B demo for the pacing proxy. No real LiteLLM, no real API spend,
no Docker -- run it straight off this checkout to see the actual behavioral
difference the proxy makes, per docs/design/rate-limiter-plan.md section 3.

Fires the *same* burst of N requests twice against a mock LiteLLM-shaped
upstream (a tiny in-process HTTP server, not the real thing):

  A) directly at the mock upstream         -- the "old" / control path
  B) through the real pacing-proxy main.py -- the "new" / treatment path

The mock upstream tracks a scripted, deterministic "spend" that climbs by a
fixed dollar increment per successful request (not real dollars, not
wall-clock time), and hard-rejects with 429 once spend >= budget -- mirroring
LiteLLM's own hard budget cutoff. Because it's request-count-driven, the 80%
soft-limit threshold and the 100% hard-cutoff trigger at the same request
index on every run: fully deterministic, no live API cost.

What this proves, concretely (see the "Verification" section printed at the
end):
  - old: near-zero, flat spacing between requests, right up until a hard
    reject with no warning.
  - new: same flat spacing early on, then delay ramps up as spend crosses the
    soft threshold, and it *still* hard-rejects at 100% -- proving the proxy
    doesn't swallow or bypass the real cutoff, only adds a curve in front of it.

Usage:
    uv run python oss-crs-infra/pacing-proxy/demo_ab.py
    uv run python oss-crs-infra/pacing-proxy/demo_ab.py --requests 40 --budget 2.0
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

import requests

PROXY_DIR = os.path.dirname(os.path.abspath(__file__))
API_KEY = "demo-key"


# --------------------------------------------------------------------------
# Mock LiteLLM-shaped upstream: tracks a scripted spend, hard-rejects at
# budget like the real LiteLLM does, resettable between runs A and B.
# --------------------------------------------------------------------------
class _MockState:
    def __init__(self, budget: float, increment: float):
        self.budget = budget
        self.increment = increment
        self.spend = 0.0
        self.lock = threading.Lock()

    def reset(self):
        with self.lock:
            self.spend = 0.0

    def handle_completion(self) -> int:
        """Returns the HTTP status the mock upstream would send."""
        with self.lock:
            if self.spend >= self.budget:
                return 429
            self.spend += self.increment
            return 200

    def info(self) -> tuple[float, float]:
        with self.lock:
            return self.spend, self.budget


def _make_mock_handler(state: _MockState):
    class MockUpstreamHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/key/info":
                spend, budget = state.info()
                body = json.dumps({"info": {"spend": spend, "max_budget": budget}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            path = urlparse(self.path).path
            if path == "/__reset":
                state.reset()
                status = 200
            else:
                status = state.handle_completion()
            body = b'{"ok": true}' if status == 200 else b'{"error": "budget exceeded"}'
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            pass

    return MockUpstreamHandler


def start_mock_upstream(budget: float, increment: float) -> tuple[ThreadingHTTPServer, int, _MockState]:
    state = _MockState(budget, increment)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_mock_handler(state))
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, state


# --------------------------------------------------------------------------
# Load generator: N sequential POSTs, timed. Same function drives both runs.
# --------------------------------------------------------------------------
def run_load(base_url: str, n: int, mock_base: str) -> list[dict]:
    """`base_url` is what's under test (mock directly, or through the proxy).
    `mock_base` is always the mock upstream itself -- ground-truth ledger for
    ``spend``/``budget``, queried fresh right after each request so every row
    reflects spend *at that point in the run*, not the run's final value."""
    results = []
    run_start = time.monotonic()
    for i in range(1, n + 1):
        sent_at = time.monotonic() - run_start
        t0 = time.monotonic()
        try:
            resp = requests.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {API_KEY}"},
                json={"messages": [{"role": "user", "content": "demo"}]},
                timeout=60,
            )
            status = resp.status_code
        except requests.exceptions.RequestException as e:
            status = -1
            print(f"request {i} failed: {e}")
        elapsed = time.monotonic() - t0

        spend, budget = 0.0, 0.0
        try:
            info_resp = requests.get(f"{mock_base}/key/info", params={"key": API_KEY}, timeout=5)
            info = info_resp.json().get("info", {})
            spend = info.get("spend", 0.0)
            budget = info.get("max_budget", 0.0)
        except requests.exceptions.RequestException:
            pass

        results.append({
            "index": i, "sent_at": sent_at, "elapsed": elapsed,
            "status": status, "spend": spend, "budget": budget,
        })
    return results


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------
def sparkline(results: list[dict], scale_max: float) -> str:
    blocks = " ▁▂▃▄▅▆▇█"
    out = []
    for row in results:
        if row["status"] == 429:
            out.append("X")
        elif row["status"] != 200:
            out.append("?")
        else:
            level = min(len(blocks) - 1, int((row["elapsed"] / scale_max) * (len(blocks) - 1)) + 1)
            out.append(blocks[level])
    return "".join(out)


def print_report(old: list[dict], new: list[dict]):
    scale_max = max(
        max((r["elapsed"] for r in old if r["status"] == 200), default=0.001),
        max((r["elapsed"] for r in new if r["status"] == 200), default=0.001),
    )
    print("\n=== Per-request elapsed time (each char = 1 request, X = hard 429 reject) ===")
    print(f"old (direct):    {sparkline(old, scale_max)}")
    print(f"new (via proxy): {sparkline(new, scale_max)}")

    print("\n=== Verification ===")
    old_ok_elapsed = [r["elapsed"] for r in old if r["status"] == 200]
    old_rejects = [r["index"] for r in old if r["status"] == 429]
    new_ok = [r for r in new if r["status"] == 200]
    new_rejects = [r["index"] for r in new if r["status"] == 429]

    flat = max(old_ok_elapsed) < 0.05 if old_ok_elapsed else True
    print(f"[{'PASS' if flat else 'FAIL'}] old: pre-cutoff requests are flat/unpaced "
          f"(max elapsed {max(old_ok_elapsed, default=0):.3f}s, expect < 0.05s)")
    print(f"[{'PASS' if old_rejects else 'FAIL'}] old: hits a hard reject with no warning "
          f"(first reject at request #{old_rejects[0] if old_rejects else 'none'})")

    ramps = [r["elapsed"] for r in new_ok]
    is_ramping = len(ramps) >= 2 and ramps[-1] > ramps[0] + 0.05
    print(f"[{'PASS' if is_ramping else 'FAIL'}] new: delay increases as spend approaches budget "
          f"(first allowed elapsed {ramps[0]:.3f}s -> last allowed elapsed {ramps[-1]:.3f}s)"
          if ramps else "[FAIL] new: no successful requests to measure a ramp on")
    print(f"[{'PASS' if new_rejects else 'FAIL'}] new: LiteLLM's hard cutoff still fires through the proxy "
          f"(first reject at request #{new_rejects[0] if new_rejects else 'none'})")


def write_csv(path: str, old: list[dict], new: list[dict]):
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["run", "request_index", "sent_at_s", "elapsed_s", "status", "spend", "budget"])
        for label, rows in (("old", old), ("new", new)):
            for r in rows:
                writer.writerow([label, r["index"], f"{r['sent_at']:.4f}", f"{r['elapsed']:.4f}",
                                  r["status"], r.get("spend", ""), r.get("budget", "")])
    print(f"\nWrote {path}")


# --------------------------------------------------------------------------
def wait_for_server(url: str, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            requests.get(url, timeout=0.5)
            return
        except requests.exceptions.RequestException:
            time.sleep(0.1)
    raise RuntimeError(f"server at {url} did not come up within {timeout}s")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--requests", type=int, default=30)
    parser.add_argument("--budget", type=float, default=1.0)
    parser.add_argument("--rate-per-min", type=float, default=600.0, help="proxy pacer rate (requests/min)")
    parser.add_argument("--burst", type=float, default=3.0, help="proxy pacer burst capacity")
    parser.add_argument("--threshold", type=float, default=0.8, help="soft-limit threshold fraction")
    parser.add_argument("--max-delay", type=float, default=3.0, help="soft-limit max delay, seconds (demo-scale, not prod)")
    args = parser.parse_args()

    # Spend reaches 100% of budget at 80% of --requests, leaving the tail to
    # demonstrate the hard cutoff. Soft threshold (default 80% of budget) is
    # crossed at 64% of --requests.
    increment = args.budget / (args.requests * 0.8)

    mock_server, mock_port, mock_state = start_mock_upstream(args.budget, increment)
    mock_base = f"http://127.0.0.1:{mock_port}"
    print(f"[demo] mock upstream on {mock_base} (budget=${args.budget}, increment=${increment:.4f}/req)")

    try:
        # --- Run A: old / direct ---
        print(f"\n[demo] Run A (old): {args.requests} requests directly at the mock upstream")
        old_results = run_load(mock_base, args.requests, mock_base)

        requests.post(f"{mock_base}/__reset", timeout=5)

        # --- Run B: new / through the real pacing-proxy ---
        master_key_file = tempfile.NamedTemporaryFile(mode="w", suffix=".key", delete=False)
        master_key_file.write("demo-master-key\n")
        master_key_file.close()

        proxy_env = os.environ.copy()
        proxy_env.update({
            "LITELLM_API_URL": mock_base,
            "LITELLM_MASTER_KEY_FILE": master_key_file.name,
            "PACING_PROXY_LISTEN_PORT": "0",  # overridden below via a fixed free port
            "PACING_PROXY_RATE_PER_MIN": str(args.rate_per_min),
            "PACING_PROXY_BURST_CAPACITY": str(args.burst),
            "PACING_PROXY_SOFT_THRESHOLD": str(args.threshold),
            "PACING_PROXY_MAX_DELAY_SEC": str(args.max_delay),
            "PACING_PROXY_SPEND_CACHE_SEC": "0",  # demo wants every request's spend fresh
        })
        # http.server doesn't support port 0 passthrough via env cleanly here,
        # so just pick a free local port ourselves.
        import socket
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            proxy_port = s.getsockname()[1]
        proxy_env["PACING_PROXY_LISTEN_PORT"] = str(proxy_port)
        proxy_base = f"http://127.0.0.1:{proxy_port}"

        print(f"[demo] starting pacing-proxy on {proxy_base} -> upstream {mock_base}")
        proxy_proc = subprocess.Popen(
            [sys.executable, os.path.join(PROXY_DIR, "main.py")],
            cwd=PROXY_DIR,
            env=proxy_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        proxy_log: list[str] = []

        def _drain_proxy_log():
            for line in proxy_proc.stdout:
                proxy_log.append(line.rstrip())

        threading.Thread(target=_drain_proxy_log, daemon=True).start()

        try:
            wait_for_server(f"{proxy_base}/key/info", timeout=5)
            print(f"[demo] Run B (new): {args.requests} requests through the pacing-proxy")
            new_results = run_load(proxy_base, args.requests, mock_base)
        finally:
            proxy_proc.terminate()
            try:
                proxy_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proxy_proc.kill()

        print("\n=== Pacing-proxy log excerpt (delay provenance) ===")
        delay_lines = [l for l in proxy_log if "pace_delay" in l]
        for line in delay_lines[:5] + (["..."] if len(delay_lines) > 10 else []) + delay_lines[-5:]:
            print(line)
        if not delay_lines:
            print("(no delay lines logged -- check PACING_PROXY_* env and mock upstream reachability)")

        print_report(old_results, new_results)
        write_csv(os.path.join(PROXY_DIR, "ab_demo_results.csv"), old_results, new_results)

    finally:
        mock_server.shutdown()
        try:
            os.unlink(master_key_file.name)
        except (NameError, OSError):
            pass


if __name__ == "__main__":
    main()
