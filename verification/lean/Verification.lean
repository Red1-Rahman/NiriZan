-- Root module: import every proof module here so `lake build` checks them all.
import Verification.HolmBonferroni
-- Generated list of `#print axioms` checks. Regenerate after adding theorems:
--   python verification/scripts/audit_proofs.py --emit-axiom-check verification/lean/Verification/AxiomCheck.lean verification/lean
import Verification.AxiomCheck
