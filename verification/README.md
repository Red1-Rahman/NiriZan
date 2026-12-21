# Verification ledger

Formal CI verifies one high-leverage decision component in NiriZan:
`nirizan.metrics.stats.holm_bonferroni`. See
`.github/workflows/formal-ci.yml` for the standalone workflow (it does not
rerun the unit, lint, or typing jobs in `ci.yml`).

## Why this component

`holm_bonferroni` is the multiple-testing correction shared by the regression
comparator (`regression/comparator.py`), the multivariate structure track
(`regression/multivariate.py`), judge-drift attribution
(`trust/attribution.py`), and the logging wrappers in
`metrics/statistical_gating.py` and `regression/thresholds.py`. A wrong
step-down decision changes which metrics block a deployment, so a bug here
directly affects gating correctness. It is small, pure, and has branch
behavior (stop after the first failed threshold) that ordinary example tests
only sample.

## Verified entry

| Component | Property (English) | Tool / version | Verified artifact | Assumptions | Status |
|---|---|---|---|---|---|
| `holm_bonferroni` in `src/nirizan/metrics/stats.py` | **P1. Length:** for every family of `m` sorted p-values, output has exactly `m` decisions.<br>**P2. Pass step:** provided all earlier comparisons passed (the procedure reached this rank), if the current p-value is `<= alpha / remaining`, it is rejected and the procedure continues.<br>**P3. Stop step:** provided all earlier comparisons passed (the procedure reached this rank), if the current p-value is not `<= alpha / remaining`, it is not rejected and every later-ranked hypothesis is also not rejected.<br>**P4. Shape:** decisions are a true prefix followed by a false suffix (a rejected hypothesis implies all earlier-ranked ones were rejected; a non-rejection implies all later-ranked ones are non-rejections).<br>**P5. All-rejected characterization:** every hypothesis is rejected iff every p-value meets its own per-rank threshold `alpha / (m - k + 1)`.<br>**P6. Real-code contract:** empty input returns `{}`; alpha outside `(0, 1)` raises `ValueError`; result keys match input keys; values are bools; input is not mutated; on sampled inputs away from the exact `p == alpha / size` float-division boundary the result matches the exact model. Separately, the Python float-boundary contract holds: `<=` accepts the computed float threshold and the next representable float above it stops the chain. | Lean 4.37.1 (`lean-toolchain` pinned); Python 3.11 stdlib property checks | **MODEL:** `verification/lean/Verification/HolmBonferroni.lean` (mirrors `src/nirizan/metrics/stats.py:holm_bonferroni` after its sort step)<br>**REAL CODE:** `verification/scripts/check_properties.py` | Model: exact `Rat` arithmetic, input list already sorted by p-value, one thread. Python check: sampled differential comparison against the exact model, plus separate IEEE-754 double-boundary tests as written in the source. Key mapping and sorting are not in the Lean model; they are covered by the real-code differential checks. | Proved in Lean with no `sorry`/custom axioms; Tier 0 checks pass on the real function |

### Properties as quantifiers

Let `alpha` be a rational with `0 < alpha < 1`, and let
`p_(1) <= p_(2) <= ... <= p_(m)` be a sorted list of p-values.

1. `|holmGo alpha ps| = |ps|` for every list `ps`.
2. If every earlier comparison passed (the procedure has reached rank `k`)
   and `p_(k) <= alpha / (m - k + 1)`, hypothesis `k` is rejected and
   `holmGo` continues with rank `k + 1` (and the remaining family size
   decreases by one).
3. If every earlier comparison passed (the procedure has reached rank `k`)
   and `p_(k) > alpha / (m - k + 1)`, hypothesis `k` is not rejected and
   every hypothesis with rank `j > k` is not rejected.
4. For every `ps`, the boolean output is `true^a ++ false^(m-a)` for some
   `0 <= a <= m`.
5. `holmGo alpha ps = [true] * m` iff for every rank `k`,
   `p_(k) <= alpha / (m - k + 1)`.
6. The real Python function preserves keys, returns bools, does not mutate
   its input, rejects invalid `alpha`, matches the exact model on sampled
   inputs (excluding the exact `p == alpha / size` float-division boundary,
   where IEEE-754 rounding may legitimately differ from exact rationals), and
   separately satisfies the Python float-boundary contract: `<=` accepts a
   computed threshold and the next representable float above it stops the
   chain.

## Not covered / limits

- The Lean model idealizes Python floats as exact rationals. IEEE-754
  rounding is checked empirically by `check_properties.py` (exact boundary
  and one-ULP-above boundary cases), not proved.
- The `dict` key mapping and the `sorted(p_values.items(), key=...)` step
  happen outside the Lean model; `check_properties.py` exercises them on the
  real code. `statistical_gating.holm_bonferroni` and
  `regression.thresholds.holm_bonferroni` are logging wrappers that delegate
  to the canonical `metrics.stats.holm_bonferroni`; they are covered by the
  existing test suite in `ci.yml`.
- The statistical FWER-control theorem (probability of any false rejection
  under valid p-values) is not proved; the proof is about the step-down
  decision procedure itself.
- Concurrency, NumPy/SciPy numerics, and other statistical primitives are
  outside this entry.

### Candidate triage for future entries

| Candidate | Why it matters | Why not in this first entry |
|---|---|---|
| `metrics/stats.py: permutation_p_value` | Exact `(k+1)/(R+1)` convention drives permutation-calibrated structure tests. | Next best pure target (count/ratio bounds), planned as a separate entry after this one is synced. |
| `regression/comparator.py: classify_severity` | Effect-size threshold decision controls WARNING vs BLOCKING. | Simple ordering/threshold logic; good follow-up Lean model, lower blast radius than Holm step-down. |
| `gate/verdict.py: evaluate_gate`, `select_decision_metric` | Final pass/block decision. | Pydantic models and I/O-heavy orchestration; better served by existing contract tests plus property tests. |
| `metrics/stats.py: bootstrap_delta_ci`, `cohens_d`, Mann-Whitney wrapper | Numeric output correctness. | Floating-point and SciPy-dependent; not tractable for exact proof, use statistical/Tier 0 tests. |
| `instrumentation/otel/*` conversion round-trip | Serialization boundary. | Python/OTel integration code; optional extra; covered by existing round-trip tests. |

## Reproduce locally

From the repository root:

```bash
# 1. Lean model proof + generated axiom report
export PATH="$HOME/.elan/bin:$PATH"
BUILD_LOG="${TMPDIR:-/tmp}/nirizan-lean-build.log"
(cd verification/lean && lake build 2>&1 | tee "$BUILD_LOG")

# 2. Generated axiom check file must be current
python verification/scripts/verify_axiom_check.py

# 3. Static escape-hatch scan + authoritative #print axioms check
python verification/scripts/audit_proofs.py \
  --check-axiom-log "$BUILD_LOG" verification/

# 4. Tier 0 property/differential checks on the real Python function
python verification/scripts/check_properties.py

# 5. Proof/code synchronization check (currently warn-only in CI)
python verification/scripts/check_sync.py --warn-only
```

On Windows PowerShell, use an explicit UTF-8 build log so the audit parser can
read it:

```powershell
$env:PATH = "$env:USERPROFILE\.elan\bin;$env:PATH"
Push-Location verification/lean
lake build 2>&1 | ForEach-Object { "$_" } | Set-Content -Encoding utf8 ..\..\build.log
Pop-Location
python verification/scripts/audit_proofs.py --check-axiom-log build.log verification/
```

## Synchronization workflow

The coverage entry starts as `"synced_commit": "UNSYNCED"`. After committing
the source and proof together, confirm the model still matches the covered
file and record the commit:

```bash
python verification/scripts/check_sync.py --mark-synced holm_bonferroni
```

`formal-ci.yml` runs `check_sync.py --warn-only` initially so stale or
unsynced entries are visible without blocking; remove `--warn-only` once the
entry is marked synced and trusted.

## CI

`.github/workflows/formal-ci.yml` runs on `ubuntu-latest` only, filtered to
`verification/**`, `src/nirizan/metrics/stats.py`, and itself, plus nightly
and manual dispatch. It installs the project runtime, builds the Lean project
with pinned `leanprover/lean-action`, captures the `#print axioms` report,
runs the scripts above, and does not repeat `ci.yml`'s pytest/ruff/mypy/
import-linter jobs.
