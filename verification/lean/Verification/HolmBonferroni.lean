/-
Model of NiriZan's Holm-Bonferroni step-down procedure.

Source under verification:
  src/nirizan/metrics/stats.py : holm_bonferroni

The real function sorts the (key, p-value) pairs by p-value ascending and then
walks them once, comparing the k-th smallest p-value against
`alpha / (m - k + 1)`, where `m` is the family size. Once a comparison fails,
every remaining hypothesis is left unrejected.

This model takes the already-sorted list of p-values. At any step the current
list length equals `m - k + 1`, so the model can use `ps.length + 1` as the
divisor. Arithmetic is over exact `Rat` values; IEEE-754 rounding in the
Python implementation is an explicit assumption in verification/README.md and
is exercised by the Tier 0 property tests (verification/scripts/check_properties.py).
-/

namespace Verification

/-- Holm threshold for a family with `n` hypotheses remaining at this rank. -/
def holmThreshold (alpha : Rat) (n : Nat) : Rat :=
  alpha / (n : Rat)

/-- Step-down Holm-Bonferroni on a sorted list of p-values.
    Mirrors `nirizan.metrics.stats.holm_bonferroni` after its sort step. -/
def holmGo (alpha : Rat) : List Rat → List Bool
  | [] => []
  | p :: ps =>
      if p ≤ holmThreshold alpha (ps.length + 1) then
        true :: holmGo alpha ps
      else
        false :: List.replicate ps.length false

/-- Predicate: every element of the list meets its own Holm threshold at its
    rank within this list (with the list length as the remaining family size). -/
def AllPass (alpha : Rat) : List Rat → Prop
  | [] => True
  | p :: ps =>
      p ≤ holmThreshold alpha (ps.length + 1) ∧ AllPass alpha ps

/-- A boolean list has the step-down shape: some number of `true`s followed by
    `false`s. This is the "once the chain stops, it stays stopped" invariant. -/
inductive StepDownShape : List Bool → Prop
  | nil : StepDownShape []
  | trueCons {rest : List Bool} : StepDownShape rest → StepDownShape (true :: rest)
  | falseTail (n : Nat) : StepDownShape (false :: List.replicate n false)

/-- The result has exactly one decision per input p-value. -/
theorem holmGo_length (alpha : Rat) (ps : List Rat) :
    (holmGo alpha ps).length = ps.length := by
  induction ps with
  | nil => simp [holmGo]
  | cons p ps ih =>
      unfold holmGo
      split
      · simp [ih]
      · simp

/-- When the threshold comparison passes, the hypothesis is rejected and the
    procedure continues on the remaining family. -/
theorem holmGo_pass_step (alpha p : Rat) (ps : List Rat)
    (h : p ≤ holmThreshold alpha (ps.length + 1)) :
    holmGo alpha (p :: ps) = true :: holmGo alpha ps := by
  simp [holmGo, h]

/-- When the threshold comparison fails, the hypothesis is not rejected and
    every later hypothesis is also not rejected (step-down stops). -/
theorem holmGo_fail_stops (alpha p : Rat) (ps : List Rat)
    (h : ¬ p ≤ holmThreshold alpha (ps.length + 1)) :
    holmGo alpha (p :: ps) = false :: List.replicate ps.length false := by
  simp [holmGo, h]

/-- Every output is a true prefix followed by a false suffix. Therefore a
    hypothesis can only be rejected if all earlier-ranked hypotheses were
    rejected, and once one is not rejected no later one is rejected. -/
theorem holmGo_shape (alpha : Rat) (ps : List Rat) :
    StepDownShape (holmGo alpha ps) := by
  induction ps with
  | nil => simp [holmGo, StepDownShape.nil]
  | cons p ps ih =>
      by_cases h : p ≤ holmThreshold alpha (ps.length + 1)
      · rw [holmGo_pass_step alpha p ps h]
        exact StepDownShape.trueCons ih
      · rw [holmGo_fail_stops alpha p ps h]
        exact StepDownShape.falseTail ps.length

/-- If every p-value meets its own threshold, every hypothesis is rejected.
    No false negatives relative to the per-rank thresholds. -/
theorem holmGo_all_rejected_of_all_pass (alpha : Rat) (ps : List Rat)
    (h : AllPass alpha ps) :
    holmGo alpha ps = List.replicate ps.length true := by
  induction ps with
  | nil => simp [holmGo]
  | cons p ps ih =>
      obtain ⟨hp, hrest⟩ := h
      rw [holmGo_pass_step alpha p ps hp, ih hrest]
      simp only [List.length_cons]
      rw [List.replicate_succ]

/-- Conversely, if the output rejects everything, every p-value met its own
    threshold. -/
theorem holmGo_all_pass_of_all_rejected (alpha : Rat) (ps : List Rat)
    (h : holmGo alpha ps = List.replicate ps.length true) :
    AllPass alpha ps := by
  induction ps with
  | nil => trivial
  | cons p ps ih =>
      simp only [List.length_cons] at h
      by_cases hp : p ≤ holmThreshold alpha (ps.length + 1)
      · rw [holmGo_pass_step alpha p ps hp, List.replicate_succ] at h
        injection h with _ htail
        exact ⟨hp, ih htail⟩
      · rw [holmGo_fail_stops alpha p ps hp, List.replicate_succ] at h
        simp at h

/-- Exact characterization: all hypotheses are rejected iff every p-value
    meets its per-rank Holm threshold. -/
theorem holmGo_all_rejected_iff (alpha : Rat) (ps : List Rat) :
    holmGo alpha ps = List.replicate ps.length true ↔ AllPass alpha ps := by
  constructor
  · exact holmGo_all_pass_of_all_rejected alpha ps
  · exact holmGo_all_rejected_of_all_pass alpha ps

end Verification
