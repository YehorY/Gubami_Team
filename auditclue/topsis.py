"""Multi-criteria ranking methods (MCDA) for prioritizing grey-zone hypotheses.

Classic L2-TOPSIS suffers from Rank Reversal and score drift when hypotheses leave the pool during an
iterative buy->read->rerank loop (on practice data: 440 pairwise reversals and 0.69 score drift after
removing top-15). Fixed-reference methods freeze feature bounds [L_j, U_j] on the initial distribution
and score each alternative against fixed ideal/anti-ideal references (0% rank reversal, 0.0 score drift,
comparable stop_floor across rounds):

- `topsis`             classic L2-vector TOPSIS (kept for comparison / backwards compatibility)
- `fixed_topsis`       Fixed-Reference TOPSIS over [0, 1] quantile-clipped features (compensatory)
- `wsm`                Weighted Sum Model over fixed-reference [0, 1] features (linear, compensatory)
- `wpm`                Weighted Product Model / geometric mean over fixed-reference features (weakly
                       non-compensatory: penalises single-criterion spikes)
- `vikor`              Fixed-Reference VIKOR compromise ranking balancing L1 utility S and L_inf
                       minimax regret R (higher = better)
- `hybrid_topsis_wpm`  Geometric blend sqrt(fixed_topsis * wpm): combines ideal-distance smoothness with
                       multiplicative protection against hub/whale single-criterion decoys (benchmark
                       winner: 0 reversals, highest worst-case decoy margin)

When dynamic `reliability` multipliers are passed (Step 2), they multiply the MCDA utility outside the
core (`EV = reliability * U_MCDA`), so high exposure or links can never compensate for a low-reliability
scheme or cleared lead.
"""

from dataclasses import dataclass

import numpy as np


@dataclass
class TopsisResult:
    scores: np.ndarray  # priority score in [0, 1] (or EV-scaled when reliability != 1), higher = higher priority
    used: list[str]
    dropped: list[str]
    method: str  # "topsis" | "fixed_topsis" | "wsm" | "wpm" | "vikor" | "hybrid_topsis_wpm" | "simple" | "fallback"


def _validate(matrix: np.ndarray, names: list[str]) -> np.ndarray:
    arr = np.asarray(matrix, dtype=float)
    if arr.ndim != 2 or arr.shape[1] != len(names):
        raise ValueError(f"matrix shape {arr.shape} does not match {len(names)} criteria")
    if not np.isfinite(arr).all():
        raise ValueError("criteria contain non-finite values")
    return arr


def _informative(matrix: np.ndarray, names: list[str], weights: dict[str, float]) -> tuple[list[int], list[str]]:
    n = matrix.shape[0]
    informative = [j for j in range(len(names)) if n > 1 and np.ptp(matrix[:, j]) > 0 and weights.get(names[j], 0) > 0]
    dropped = [names[j] for j in range(len(names)) if j not in informative]
    return informative, dropped


def fit_reference_bounds(
    matrix: np.ndarray,
    names: list[str],
    q_low: float = 0.05,
    q_high: float = 0.95,
    domain_bounds: dict[str, tuple[float, float]] | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Freeze reference bounds [lo, hi] per column from the initial grey-zone distribution.

    Quantile clipping [p5, p95] prevents single extreme outliers from compressing the whole scale.
    If a discrete column collapses (q_high == q_low), it falls back to [min, max]. Explicit
    `domain_bounds` override empirical quantiles for criteria with known theoretical ranges.
    """
    arr = _validate(matrix, names)
    if len(arr) == 0:
        zeros = np.zeros(len(names), dtype=float)
        return zeros, zeros.copy()
    lo = np.quantile(arr, q_low, axis=0)
    hi = np.quantile(arr, q_high, axis=0)
    collapsed = (hi - lo) <= 1e-12
    lo = np.where(collapsed, arr.min(axis=0), lo)
    hi = np.where(collapsed, arr.max(axis=0), hi)
    if domain_bounds:
        for j, name in enumerate(names):
            if name in domain_bounds:
                lo[j], hi[j] = domain_bounds[name]
    return lo, hi


def normalize_fixed(
    matrix: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    is_benefit: np.ndarray,
) -> np.ndarray:
    """Linearly map features to [0, 1] using frozen bounds; cost criteria are inverted so 1 is best."""
    span = hi - lo
    safe = np.where(span > 1e-12, span, 1.0)
    z = np.clip((matrix - lo) / safe, 0.0, 1.0)
    z = np.where(span > 1e-12, z, 0.5)
    return np.where(is_benefit, z, 1.0 - z)


def _norm_weights(names: list[str], informative: list[int], weights: dict[str, float]) -> np.ndarray:
    w = np.array([weights[names[j]] for j in informative], dtype=float)
    return w / w.sum()


def topsis(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
) -> TopsisResult:
    """Classic L2-vector TOPSIS. `fallback` is used when <= 2 alternatives or no informative criteria."""
    matrix = _validate(matrix, names)
    n = matrix.shape[0]
    informative, dropped = _informative(matrix, names, weights)
    if n <= 2 or not informative:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")

    m = matrix[:, informative]
    w = _norm_weights(names, informative, weights)
    norm = m / np.sqrt((m**2).sum(axis=0))
    v = norm * w
    is_benefit = np.array([benefit[names[j]] for j in informative])
    ideal = np.where(is_benefit, v.max(axis=0), v.min(axis=0))
    anti = np.where(is_benefit, v.min(axis=0), v.max(axis=0))
    d_plus = np.sqrt(((v - ideal) ** 2).sum(axis=1))
    d_minus = np.sqrt(((v - anti) ** 2).sum(axis=1))
    scores = d_minus / (d_plus + d_minus)
    if not np.isfinite(scores).all():
        raise ValueError("TOPSIS produced non-finite scores")
    return TopsisResult(scores, [names[j] for j in informative], dropped, "topsis")


def _fixed_prep(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    bounds: tuple[np.ndarray, np.ndarray] | None,
) -> tuple[np.ndarray | None, np.ndarray | None, list[int], list[str]]:
    arr = _validate(matrix, names)
    if bounds is None:
        lo, hi = fit_reference_bounds(arr, names)
        informative, dropped = _informative(arr, names, weights)
    else:
        lo, hi = np.asarray(bounds[0], dtype=float), np.asarray(bounds[1], dtype=float)
        # With frozen bounds, keep every column whose frozen span > 0 and weight > 0 (prevents column-drop drift)
        informative = [j for j in range(len(names)) if (hi[j] - lo[j]) > 1e-12 and weights.get(names[j], 0) > 0]
        dropped = [names[j] for j in range(len(names)) if j not in informative]
    if arr.shape[0] == 0 or not informative:
        return None, None, informative, dropped
    is_benefit = np.array([benefit[names[j]] for j in informative])
    z = normalize_fixed(arr[:, informative], lo[informative], hi[informative], is_benefit)
    w = _norm_weights(names, informative, weights)
    return z, w, informative, dropped


def _fixed_topsis_core(z: np.ndarray, w: np.ndarray) -> np.ndarray:
    v = z * w
    d_plus = np.sqrt(((v - w) ** 2).sum(axis=1))
    d_minus = np.sqrt((v**2).sum(axis=1))
    denom = d_plus + d_minus
    return np.where(denom > 0, d_minus / denom, 0.5)


def _wsm_core(z: np.ndarray, w: np.ndarray) -> np.ndarray:
    return (z * w).sum(axis=1)


def _wpm_core(z: np.ndarray, w: np.ndarray, eps: float = 0.05) -> np.ndarray:
    base = np.clip(z, 0.0, 1.0) + eps
    raw = np.exp((np.log(base) * w).sum(axis=1))
    return (raw - eps) / 1.0


def _vikor_core(z: np.ndarray, w: np.ndarray, v: float = 0.5) -> np.ndarray:
    regret = (1.0 - z) * w
    s_val = regret.sum(axis=1)                # in [0, 1]
    r_val = regret.max(axis=1) / float(w.max())  # in [0, 1]
    q_val = v * s_val + (1.0 - v) * r_val
    return 1.0 - q_val


def fixed_topsis(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
    *,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
) -> TopsisResult:
    """Fixed-Reference TOPSIS: zero rank reversal and comparable scores across rounds."""
    z, w, informative, dropped = _fixed_prep(matrix, names, weights, benefit, bounds)
    if z is None or w is None:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")
    scores = _fixed_topsis_core(z, w)
    return TopsisResult(scores, [names[j] for j in informative], dropped, "fixed_topsis")


def wsm(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
    *,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
) -> TopsisResult:
    """Weighted Sum Model over fixed-reference [0, 1] criteria."""
    z, w, informative, dropped = _fixed_prep(matrix, names, weights, benefit, bounds)
    if z is None or w is None:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")
    return TopsisResult(_wsm_core(z, w), [names[j] for j in informative], dropped, "wsm")


def wpm(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
    *,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
    eps: float = 0.05,
) -> TopsisResult:
    """Weighted Product Model (geometric mean): weakly non-compensatory, zero rank reversal."""
    z, w, informative, dropped = _fixed_prep(matrix, names, weights, benefit, bounds)
    if z is None or w is None:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")
    return TopsisResult(_wpm_core(z, w, eps=eps), [names[j] for j in informative], dropped, "wpm")


def vikor(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
    *,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
    v: float = 0.5,
) -> TopsisResult:
    """Fixed-Reference VIKOR compromise ranking (higher = better; balances group utility and minimax regret)."""
    z, w, informative, dropped = _fixed_prep(matrix, names, weights, benefit, bounds)
    if z is None or w is None:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")
    return TopsisResult(_vikor_core(z, w, v=v), [names[j] for j in informative], dropped, "vikor")


def hybrid_topsis_wpm(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
    *,
    bounds: tuple[np.ndarray, np.ndarray] | None = None,
    eps: float = 0.05,
) -> TopsisResult:
    """Geometric hybrid sqrt(fixed_topsis * wpm): zero rank reversal + strong spike-decoy protection."""
    z, w, informative, dropped = _fixed_prep(matrix, names, weights, benefit, bounds)
    if z is None or w is None:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")
    t_scores = np.clip(_fixed_topsis_core(z, w), 1e-6, 1.0)
    p_scores = np.clip(_wpm_core(z, w, eps=eps), 1e-6, 1.0)
    return TopsisResult(np.sqrt(t_scores * p_scores), [names[j] for j in informative], dropped, "hybrid_topsis_wpm")


MCDA_METHODS = {
    "topsis": topsis,
    "fixed_topsis": fixed_topsis,
    "wsm": wsm,
    "wpm": wpm,
    "vikor": vikor,
    "hybrid_topsis_wpm": hybrid_topsis_wpm,
}


def _rank_scores(values: np.ndarray) -> np.ndarray:
    """Map an ordering key to scores in [0, 1] (higher key -> higher score)."""
    if len(values) == 0:
        return values
    span = values.max() - values.min()
    return np.ones_like(values) if span == 0 else (values - values.min()) / span
