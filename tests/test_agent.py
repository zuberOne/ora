"""Tests for ora/agent.py cost tracking logic."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

from ora.agent import _compute_cost


def test_compute_cost_all_zeros():
    u = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert _compute_cost(u) == 0.0


def test_compute_cost_input_only():
    from ora.agent import _COST_PER_M
    u = {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert _compute_cost(u) == round(_COST_PER_M["input"], 4)


def test_compute_cost_output_only():
    from ora.agent import _COST_PER_M
    u = {"input_tokens": 0, "output_tokens": 1_000_000, "cache_read_tokens": 0, "cache_write_tokens": 0}
    assert _compute_cost(u) == round(_COST_PER_M["output"], 4)


def test_compute_cost_mixed():
    u = {
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_read_tokens": 500,
        "cache_write_tokens": 200,
    }
    from ora.agent import _COST_PER_M
    expected = round(
        (1000 * _COST_PER_M["input"] + 100 * _COST_PER_M["output"]
         + 500 * _COST_PER_M["cache_read"] + 200 * _COST_PER_M["cache_write"]) / 1_000_000, 4
    )
    assert _compute_cost(u) == expected


def test_compute_cost_returns_4_decimal_places():
    u = {"input_tokens": 1, "output_tokens": 1, "cache_read_tokens": 1, "cache_write_tokens": 1}
    result = _compute_cost(u)
    assert isinstance(result, float)
    assert result == round(result, 4)


def test_compute_cost_cache_read_cheaper_than_input():
    cache_read = _compute_cost({"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 1_000_000, "cache_write_tokens": 0})
    full_input = _compute_cost({"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0})
    assert cache_read < full_input
