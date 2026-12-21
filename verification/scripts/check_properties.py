#!/usr/bin/env python3
"""Tier 0 property and differential checks for `stats.holm_bonferroni`.

This runs the REAL Python implementation in
`src/nirizan/metrics/stats.py` against:

1. The pure reference model that mirrors the Lean function `Verification.holmGo`
   in `verification/lean/Verification/HolmBonferroni.lean` (exact arithmetic).
2. The step-down shape invariant: decisions ordered by p-value are a true
   prefix followed by a false suffix.
3. The all-rejected characterization: every hypothesis is rejected iff every
   p-value meets its per-rank threshold alpha / (m - k + 1).
4. Boundary behavior of the Python implementation's IEEE-754 comparisons
   (`<=` passes; the next representable float above the threshold stops the
   chain), input validation, key preservation, bool results, and no input
   mutation.

Standard library only: no pytest or Hypothesis dependency in formal CI.
Exit code 0 means all properties held; 1 means a counterexample was found.
"""
from __future__ import annotations

import math
import random
import sys
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from nirizan.metrics.stats import holm_bonferroni  # noqa: E402

SEED = 20261220
RANDOM_FAMILIES = 1200
ALPHAS = (0.0625, 0.125, 0.25, 0.5)


class CheckFailure(Exception):
    """Raised with a concrete counterexample when a property fails."""


def _fail(message: str) -> None:
    raise CheckFailure(message)


def model_holm_sorted(alpha: float, ordered_p: list[float]) -> list[bool]:
    """Port of Lean `Verification.holmGo` (exact rational comparison).

    Mirrors verification/lean/Verification/HolmBonferroni.lean. The divisor is
    the length of the current list, which equals m - k + 1 for the k-th item.
    """
    alpha_q = Fraction.from_float(alpha)

    def go(ps: list[float]) -> list[bool]:
        if not ps:
            return []
        p = ps[0]
        rest = ps[1:]
        threshold = alpha_q / len(ps)
        if Fraction.from_float(p) <= threshold:
            return [True, *go(rest)]
        return [False, *([False] * len(rest))]

    return go(ordered_p)


def model_holm(p_values: dict[str, float], alpha: float) -> dict[str, bool]:
    ordered = sorted(p_values.items(), key=lambda item: item[1])
    decisions = model_holm_sorted(alpha, [p for _, p in ordered])
    return {key: decision for (key, _), decision in zip(ordered, decisions, strict=True)}


def all_pass_exact(alpha: float, ordered_p: list[float]) -> bool:
    """Independent statement of the per-rank threshold predicate `AllPass`."""
    alpha_q = Fraction.from_float(alpha)
    return all(
        Fraction.from_float(p) <= alpha_q / (len(ordered_p) - index)
        for index, p in enumerate(ordered_p)
    )


def is_step_down_shape(decisions: list[bool]) -> bool:
    seen_false = False
    for decision in decisions:
        if not decision:
            seen_false = True
        elif seen_false:
            return False
    return True


def check_rejects_invalid_alpha() -> int:
    bad_alphas = (0.0, 1.0, -0.1, 1.1, float("nan"), float("inf"), float("-inf"))
    for alpha in bad_alphas:
        for mapping in ({"m1": 0.01}, {}):
            try:
                holm_bonferroni(mapping, alpha=alpha)
            except ValueError:
                continue
            _fail(f"alpha={alpha!r} with input={mapping!r} did not raise ValueError")
    return len(bad_alphas) * 2


def check_empty_input() -> int:
    for alpha in ALPHAS:
        result = holm_bonferroni({}, alpha=alpha)
        if result != {}:
            _fail(f"empty input with alpha={alpha} returned {result!r}, expected {{}}")
    return len(ALPHAS)


def check_random_families() -> int:
    rng = random.Random(SEED)
    checks = 0
    for case_index in range(RANDOM_FAMILIES):
        size = rng.randint(1, 12)
        alpha = rng.choice(ALPHAS)
        p_values: dict[str, float] = {}
        for index in range(size):
            # Continuous values avoid accidental exact ties with thresholds;
            # ties are exercised explicitly by check_ties().
            p_values[f"metric_{index}"] = rng.random()
        snapshot = dict(p_values)

        result = holm_bonferroni(p_values, alpha=alpha)

        if p_values != snapshot:
            _fail(f"case {case_index}: input mapping was mutated")
        if set(result) != set(p_values):
            _fail(
                f"case {case_index}: result keys {sorted(result)} != "
                f"input keys {sorted(p_values)}"
            )
        if any(type(value) is not bool for value in result.values()):
            _fail(f"case {case_index}: result contains non-bool values: {result!r}")

        ordered = sorted(p_values.items(), key=lambda item: item[1])
        ordered_names = [key for key, _ in ordered]
        ordered_p = [p for _, p in ordered]
        actual = [result[key] for key in ordered_names]

        if not is_step_down_shape(actual):
            _fail(
                f"case {case_index}: decisions not a true-prefix/false-suffix "
                f"shape for alpha={alpha}, p={ordered_p}: {actual}"
            )

        expected = model_holm(p_values, alpha)
        if result != expected:
            _fail(
                f"case {case_index}: differential mismatch for alpha={alpha}, "
                f"p={p_values}: actual={result}, model={expected}"
            )

        expected_all_rejected = all_pass_exact(alpha, ordered_p)
        if all(result.values()) != expected_all_rejected:
            _fail(
                f"case {case_index}: all-rejected characterization failed for "
                f"alpha={alpha}, p={ordered_p}: result={result}, "
                f"all_pass={expected_all_rejected}"
            )
        checks += 1
    return checks


def check_ties() -> int:
    checks = 0
    for alpha in ALPHAS:
        for size in range(1, 11):
            for p in (0.0, 0.001, 0.01, alpha / size, alpha / (size + 1), 0.5, 1.0):
                p_values = {f"m{i}": p for i in range(size)}
                result = holm_bonferroni(p_values, alpha=alpha)
                ordered = [result[f"m{i}"] for i in range(size)]
                if not is_step_down_shape(ordered):
                    _fail(
                        f"ties: non-step-down shape for alpha={alpha}, size={size}, p={p}: {ordered}"
                    )
                expected_all = p <= alpha / size
                if any(value != expected_all for value in result.values()):
                    _fail(
                        f"ties: expected every decision={expected_all} for "
                        f"alpha={alpha}, size={size}, p={p}, got {ordered}"
                    )
                expected = model_holm(p_values, alpha)
                # Skip exact-model comparison only on the exact boundary where
                # float division may round differently from rational division.
                if result != expected and p != alpha / size:
                    _fail(
                        f"ties: differential mismatch alpha={alpha}, size={size}, "
                        f"p={p}: actual={result}, model={expected}"
                    )
                if result != expected and p == alpha / size and p <= alpha / size:
                    # On the float-computed boundary the real code keeps <=;
                    # the model should agree whenever alpha/size is exact or the
                    # rational threshold rounds to the same float.
                    exact = Fraction.from_float(alpha) / size
                    if Fraction.from_float(p) <= exact:
                        _fail(
                            f"ties: boundary mismatch alpha={alpha}, size={size}, "
                            f"p={p}: actual={result}, model={expected}"
                        )
                checks += 1
    return checks


def check_float_boundaries() -> int:
    checks = 0
    for alpha in (0.05, 0.1, 0.25, 0.5):
        for size in range(1, 9):
            for k in range(1, size + 1):
                threshold = alpha / (size - k + 1)
                keys = [f"m{i}" for i in range(size)]

                # Passing exactly at the computed threshold: <= accepts it.
                at_boundary = {key: 0.0 for key in keys}
                for key in keys[k - 1:]:
                    at_boundary[key] = threshold
                at_result = holm_bonferroni(at_boundary, alpha=alpha)
                if not all(at_result.values()):
                    _fail(
                        f"boundary: <= should accept rank {k} and all later ranks at "
                        f"threshold alpha={alpha}, size={size}, threshold={threshold!r}"
                    )

                # One ULP above the computed threshold must stop the chain.
                above = math.nextafter(threshold, math.inf)
                just_above = {key: 0.0 for key in keys}
                for key in keys[k - 1:]:
                    just_above[key] = above
                above_result = holm_bonferroni(just_above, alpha=alpha)
                ordered_above = sorted(
                    keys, key=lambda key: (just_above[key], keys.index(key))
                )
                expected_above = [
                    index < k - 1 for index in range(size)
                ]
                actual_above = [above_result[key] for key in ordered_above]
                if actual_above != expected_above:
                    _fail(
                        f"boundary: expected stop at first p>threshold for "
                        f"alpha={alpha}, size={size}, k={k}: expected={expected_above}, "
                        f"actual={actual_above}"
                    )
                checks += 1
    return checks


def main() -> int:
    checks = [
        ("empty input", check_empty_input),
        ("invalid alpha contract", check_rejects_invalid_alpha),
        ("random families (keys, shape, differential, all-rejected)", check_random_families),
        ("tied p-values", check_ties),
        ("IEEE-754 threshold boundaries (<= accepts, next float stops)", check_float_boundaries),
    ]
    total = 0
    try:
        for name, fn in checks:
            count = fn()
            total += count
            print(f"ok  {name}: {count} case(s)")
    except CheckFailure as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"\nOK: {total} Tier 0 property/differential checks passed for holm_bonferroni.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
