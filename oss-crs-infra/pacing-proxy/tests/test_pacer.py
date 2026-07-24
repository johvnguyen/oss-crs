import pytest

import pacer
from pacer import TokenBucket


class FakeClock:
    """Manually-advanced clock so tests don't do any real sleeping."""

    def __init__(self, start: float = 0.0):
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def test_allows_burst_up_to_capacity_then_delays():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, capacity=3, clock=clock)
    assert bucket.reserve() == pytest.approx(0.0)
    assert bucket.reserve() == pytest.approx(0.0)
    assert bucket.reserve() == pytest.approx(0.0)
    # 4th request in the same instant exceeds capacity -> waits one full token period
    assert bucket.reserve() == pytest.approx(1.0)


def test_refills_after_idle_period():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=2.0, capacity=1, clock=clock)
    assert bucket.reserve() == pytest.approx(0.0)  # burst token
    assert bucket.reserve() == pytest.approx(0.5)  # queued, next slot 0.5s out
    clock.advance(10.0)  # plenty of time to fully refill
    assert bucket.reserve() == pytest.approx(0.0)  # caught up, capacity available again


def test_partial_refill_is_proportional_to_elapsed_time():
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=4.0, capacity=1, clock=clock)
    bucket.reserve()  # consumes the burst token
    clock.advance(0.125)  # half a token's worth of time at 4/sec
    delay = bucket.reserve()
    assert delay == pytest.approx(0.125)


def test_rejects_non_positive_rate():
    with pytest.raises(ValueError):
        TokenBucket(rate_per_sec=0, capacity=1)


def test_rejects_non_positive_capacity():
    with pytest.raises(ValueError):
        TokenBucket(rate_per_sec=1, capacity=0)


def test_acquire_sleeps_for_the_reserved_delay(monkeypatch):
    clock = FakeClock()
    bucket = TokenBucket(rate_per_sec=1.0, capacity=1, clock=clock)
    bucket.reserve()  # consume the burst token so the next call must wait

    slept = []
    monkeypatch.setattr(pacer.time, "sleep", lambda s: slept.append(s))

    delay = bucket.acquire()
    assert delay == pytest.approx(1.0)
    assert slept == [pytest.approx(1.0)]
