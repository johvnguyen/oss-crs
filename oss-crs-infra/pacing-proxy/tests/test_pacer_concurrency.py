"""Concurrency test: this is the piece meant to catch a naive
"read bucket state, then update it" race under real concurrent load. Uses the
real clock (not a fake one) and real threads/sleeps on purpose -- the bug this
guards against only shows up under actual concurrent timing pressure.
"""
import threading
import time

from pacer import TokenBucket


def test_concurrent_acquire_never_exceeds_configured_rate():
    rate = 50.0  # tokens/sec
    capacity = 5
    bucket = TokenBucket(rate_per_sec=rate, capacity=capacity)

    n_threads = 20
    n_per_thread = 5  # 100 total requests, well above capacity
    grant_times: list[float] = []
    grant_lock = threading.Lock()

    def worker():
        for _ in range(n_per_thread):
            bucket.acquire()
            with grant_lock:
                grant_times.append(time.monotonic())

    start = time.monotonic()
    threads = [threading.Thread(target=worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    grant_times.sort()
    total_granted = len(grant_times)
    elapsed = grant_times[-1] - start

    # A correct bucket can grant at most capacity + rate*elapsed tokens by any
    # point in time. A racy "read-then-write without a lock" implementation
    # over-grants under this much concurrency and blows past this bound.
    max_allowed = capacity + rate * elapsed + 1  # +1 request of scheduling slack
    assert total_granted <= max_allowed, (
        f"granted {total_granted} requests in {elapsed:.3f}s "
        f"(rate={rate}/s, capacity={capacity}) -- exceeds {max_allowed:.1f}, "
        "looks like a race in TokenBucket.reserve()"
    )
