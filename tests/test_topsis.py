import numpy as np
import pytest

from auditclue.topsis import (
    MCDA_METHODS,
    fit_reference_bounds,
    fixed_topsis,
    hybrid_topsis_wpm,
    topsis,
    vikor,
    wpm,
    wsm,
)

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


@pytest.mark.parametrize("method_name", ["fixed_topsis", "wsm", "wpm", "vikor", "hybrid_topsis_wpm"])
def test_fixed_reference_methods_have_zero_rank_reversal_and_zero_drift(method_name):
    names = ["points", "exposure", "linked", "density"]
    w = {"points": 1.5, "exposure": 1.0, "linked": 0.8, "density": 0.9}
    benefit = {n: True for n in names}
    mat = np.array([
        [6.0, 12.0, 2.0, 3.0],
        [6.0, 11.0, 1.0, 2.5],
        [3.0, 10.5, 0.5, 4.0],
        [3.0, 9.0, 0.0, 1.0],
        [3.0, 13.0, 0.0, 0.7],
        [6.0, 8.5, 1.5, 2.0],
    ])
    bounds = fit_reference_bounds(mat, names)
    fn = MCDA_METHODS[method_name]
    full = fn(mat, names, w, benefit, fallback=np.zeros(len(mat)), bounds=bounds)
    assert full.method == method_name
    assert np.all((full.scores >= 0.0) & (full.scores <= 1.0))

    # Removing the top 2 rows must not shift a single remaining score or reverse any pair
    order = np.argsort(-full.scores)
    keep = np.ones(len(mat), dtype=bool)
    keep[order[:2]] = False
    sub = fn(mat[keep], names, w, benefit, fallback=np.zeros(int(keep.sum())), bounds=bounds)
    assert np.allclose(full.scores[keep], sub.scores, atol=1e-12)


def test_hybrid_topsis_wpm_resists_single_criterion_decoy_spikes():
    names = ["points", "exposure", "linked", "density"]
    w = {"points": 1.5, "exposure": 1.0, "linked": 0.8, "density": 0.9}
    benefit = {n: True for n in names}
    # Row 0: balanced strong case; Row 1: hub spike (huge linked, weak rest); Row 2: whale spike (huge exposure, weak rest)
    mat = np.array([
        [6.0, 11.4, 1.1, 2.8],
        [3.0, 5.7, 2.6, 0.7],
        [3.0, 15.4, 0.0, 0.7],
        [3.0, 9.0, 0.0, 1.1],
        [3.0, 9.5, 0.7, 1.4],
    ])
    bounds = fit_reference_bounds(mat, names, domain_bounds={"points": (3.0, 6.0)})
    res = hybrid_topsis_wpm(mat, names, w, benefit, fallback=np.zeros(len(mat)), bounds=bounds)
    assert int(np.argmax(res.scores)) == 0
    assert res.scores[0] > res.scores[1] and res.scores[0] > res.scores[2]
    # Also verify vikor, fixed_topsis, wpm, wsm all agree row 0 wins
    for fn in (fixed_topsis, wsm, wpm, vikor):
        assert int(np.argmax(fn(mat, names, w, benefit, fallback=np.zeros(len(mat)), bounds=bounds).scores)) == 0
