"""TOPSIS with the guards the investigation needs.

- A criterion with zero variance (constant, including all zero) carries no information and would make the
  normalization divide by zero; it is dropped and the remaining weights are renormalized.
- With no informative criterion left, or with at most two alternatives, the caller's fallback order is used.
- Any non-finite score is an error, never a silent zero.
"""

from dataclasses import dataclass

import numpy as np


@dataclass
class TopsisResult:
    scores: np.ndarray  # closeness in [0, 1], higher = higher priority
    used: list[str]
    dropped: list[str]
    method: str  # "topsis" | "fallback"


def topsis(
    matrix: np.ndarray,
    names: list[str],
    weights: dict[str, float],
    benefit: dict[str, bool],
    fallback: np.ndarray,
) -> TopsisResult:
    """Score alternatives (rows) on criteria (columns). `fallback` is used when TOPSIS is not meaningful."""
    matrix = np.asarray(matrix, dtype=float)
    if matrix.ndim != 2 or matrix.shape[1] != len(names):
        raise ValueError(f"matrix shape {matrix.shape} does not match {len(names)} criteria")
    if not np.isfinite(matrix).all():
        raise ValueError("criteria contain non-finite values")
    n = matrix.shape[0]
    informative = [j for j in range(len(names)) if n > 1 and np.ptp(matrix[:, j]) > 0 and weights.get(names[j], 0) > 0]
    dropped = [names[j] for j in range(len(names)) if j not in informative]
    if n <= 2 or not informative:
        return TopsisResult(_rank_scores(np.asarray(fallback, dtype=float)), [], dropped, "fallback")

    m = matrix[:, informative]
    w = np.array([weights[names[j]] for j in informative], dtype=float)
    w = w / w.sum()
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


def _rank_scores(values: np.ndarray) -> np.ndarray:
    """Map an ordering key to scores in [0, 1] (higher key -> higher score)."""
    if len(values) == 0:
        return values
    span = values.max() - values.min()
    return np.ones_like(values) if span == 0 else (values - values.min()) / span
