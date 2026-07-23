import pytest

from soft_limit import soft_limit_delay


def test_zero_below_threshold():
    assert soft_limit_delay(spend=50, budget=100, threshold=0.8, max_delay=30) == 0.0
    assert soft_limit_delay(spend=79.99, budget=100, threshold=0.8, max_delay=30) == 0.0


def test_exactly_at_threshold_is_still_zero():
    assert soft_limit_delay(spend=80, budget=100, threshold=0.8, max_delay=30) == 0.0


def test_ramps_linearly_between_threshold_and_100_percent():
    # 90% is halfway between 80% and 100% -> half of max_delay
    assert soft_limit_delay(spend=90, budget=100, threshold=0.8, max_delay=30) == pytest.approx(15.0)


def test_monotonically_increasing_between_threshold_and_100_percent():
    fractions = [0.80, 0.85, 0.90, 0.95, 0.999]
    delays = [soft_limit_delay(spend=f * 100, budget=100, threshold=0.8, max_delay=30) for f in fractions]
    assert delays == sorted(delays)
    assert delays[0] == 0.0
    assert all(d < 30.0 for d in delays)


def test_caps_at_max_delay_at_and_above_100_percent():
    assert soft_limit_delay(spend=100, budget=100, threshold=0.8, max_delay=30) == 30.0
    assert soft_limit_delay(spend=150, budget=100, threshold=0.8, max_delay=30) == 30.0


def test_zero_or_negative_budget_is_safe():
    assert soft_limit_delay(spend=10, budget=0, threshold=0.8, max_delay=30) == 0.0
    assert soft_limit_delay(spend=10, budget=-5, threshold=0.8, max_delay=30) == 0.0
