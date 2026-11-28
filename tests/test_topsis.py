import numpy as np
import pytest

from auditclue.topsis import topsis

NAMES = ["a", "b"]
W = {"a": 1.0, "b": 1.0}
BENEFIT = {"a": True, "b": True}


def test_ranks_by_informative_criteria():
    result = topsis(np.array([[1, 5], [3, 5], [2, 5]]), NAMES, W, BENEFIT, fallback=np.zeros(3))
    assert result.method == "topsis"
    assert result.dropped == ["b"]  # constant column carries no information
    assert list(np.argsort(-result.scores)) == [1, 2, 0]


def test_all_zero_column_is_dropped_not_nan():
    result = topsis(np.array([[1, 0], [3, 0], [2, 0]]), NAMES, W, BENEFIT, fallback=np.zeros(3))
    assert np.isfinite(result.scores).all()
    assert result.dropped == ["b"]
    assert int(np.argmax(result.scores)) == 1


def test_no_informative_column_uses_fallback():
    result = topsis(np.array([[1, 1], [1, 1], [1, 1]]), NAMES, W, BENEFIT, fallback=np.array([0.0, 2.0, 1.0]))
    assert result.method == "fallback"
    assert int(np.argmax(result.scores)) == 1


def test_two_alternatives_use_fallback():
    result = topsis(np.array([[1, 2], [3, 1]]), NAMES, W, BENEFIT, fallback=np.array([5.0, 1.0]))
    assert result.method == "fallback"
    assert int(np.argmax(result.scores)) == 0


def test_cost_criterion_prefers_lower_values():
    result = topsis(np.array([[1, 0], [1, 1], [2, 0]]), NAMES, W, {"a": True, "b": False}, fallback=np.zeros(3))
    assert int(np.argmax(result.scores)) == 2
    assert int(np.argmin(result.scores)) == 1


def test_non_finite_input_is_an_error():
    with pytest.raises(ValueError, match="non-finite"):
        topsis(np.array([[1, np.nan], [2, 1], [3, 2]]), NAMES, W, BENEFIT, fallback=np.zeros(3))
