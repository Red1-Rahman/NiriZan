#!/usr/bin/env python3
"""Verify that verification/lean/Verification/AxiomCheck.lean is current.

The generated file lists `#print axioms` for every public theorem so `lake
build` emits an authoritative escape-hatch report. If a theorem is added,
removed, or renamed without regenerating this file, the report would be
incomplete even though the Lake build still succeeds. This check fails loudly.

Regenerate with:
    python verification/scripts/audit_proofs.py \
        --emit-axiom-check verification/lean/Verification/AxiomCheck.lean \
        verification/lean
"""
from __future__ import annotations

import difflib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import audit_proofs  # noqa: E402


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    lean_dir = root / "verification" / "lean"
    axiom_check = lean_dir / "Verification" / "AxiomCheck.lean"

    if not axiom_check.is_file():
        print(f"FAIL: missing {axiom_check.relative_to(root).as_posix()}", file=sys.stderr)
        return 1

    try:
        expected = audit_proofs.render_axiom_check([str(lean_dir)])
    except (ValueError, OSError) as exc:
        print(f"FAIL: cannot generate expected AxiomCheck.lean: {exc}", file=sys.stderr)
        return 1

    actual = axiom_check.read_text(encoding="utf-8")
    if actual != expected:
        print(
            "FAIL: Verification/AxiomCheck.lean is stale. Regenerate with:\n"
            "  python verification/scripts/audit_proofs.py "
            "--emit-axiom-check verification/lean/Verification/AxiomCheck.lean "
            "verification/lean",
            file=sys.stderr,
        )
        diff = difflib.unified_diff(
            actual.splitlines(),
            expected.splitlines(),
            fromfile="committed AxiomCheck.lean",
            tofile="expected AxiomCheck.lean",
            lineterm="",
        )
        for line in diff:
            print(line, file=sys.stderr)
        return 1

    print("OK: AxiomCheck.lean is up to date with all public theorems.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
