#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Graduated soft-limit delay as spend approaches a key's LiteLLM budget.

LiteLLM's own `max_budget` enforcement is a hard, binary cutoff at 100% of
budget -- this function is what sits in front of it: 0 delay below
`threshold`, ramping linearly up to `max_delay` as spend goes threshold ->
100%, capped at `max_delay` at and beyond 100% (LiteLLM itself is what
actually rejects at that point; this only shapes the approach to it).
"""


def soft_limit_delay(
    spend: float,
    budget: float,
    threshold: float = 0.8,
    max_delay: float = 30.0,
) -> float:
    if budget <= 0:
        return 0.0
    fraction = spend / budget
    if fraction < threshold:
        return 0.0
    if fraction >= 1.0:
        return max_delay
    progress = (fraction - threshold) / (1.0 - threshold)
    return max_delay * progress
