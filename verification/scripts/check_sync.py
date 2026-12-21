#!/usr/bin/env python3
"""Detect stale verification: code covered by a proof changed after the proof was last confirmed.

Reads verification/coverage.json (schema in references/spec-writing.md) and, for each entry,
compares the files it covers against the commit in `synced_commit`.

Usage:
    python check_sync.py                       # check, exit 1 if anything is stale
    python check_sync.py --warn-only           # report but always exit 0 (non-blocking CI)
    python check_sync.py --strict-artifacts    # also fail when a proof file changed since sync
    python check_sync.py --mark-synced ID ...  # set synced_commit of the given ids to HEAD
    python check_sync.py --file path/to/coverage.json

Works from any directory inside the repository: the default coverage file and every path in
it are resolved against the repository root, not the current directory.

Only run --mark-synced AFTER confirming the model/proof still describes the covered code at
HEAD. It refuses if covered files or the proof artifact are missing from HEAD or have
uncommitted changes, and fails closed if Git status itself fails.

Security notes (see SECURITY.md): the only external program run is `git`, located with
shutil.which, called with an argument list (never a shell), a timeout, literal pathspecs and
a fixed set of read-only subcommands. `synced_commit` must be a hex hash and every path must be
repository-relative with no `..`, so a hostile coverage.json cannot inject git options or
reach outside the repository. The script makes no network calls and writes only the coverage
file, and only with --mark-synced.

Exit codes: 0 ok, 1 stale/problem, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath, PureWindowsPath

UNSYNCED = "UNSYNCED"
SHA_RE = re.compile(r"[0-9a-fA-F]{7,64}")
ID_RE = re.compile(r"[A-Za-z0-9_.\-]+")
REQUIRED = ("id", "property", "tool", "artifact", "covers", "synced_commit")
OPTIONAL = ("notes",)
GIT_TIMEOUT_SECONDS = 60
ALLOWED_GIT_SUBCOMMANDS = frozenset({"rev-parse", "cat-file", "diff", "status", "ls-tree"})  # all read-only


class UsageError(Exception):
    """Bad input or environment. Reported as exit code 2."""


class GitError(Exception):
    """A git query failed; its output must not be interpreted as a clean result."""


def _subcommand(args: tuple[str, ...]) -> str:
    rest = list(args)
    while len(rest) >= 2 and rest[0] == "-c":  # skip leading `-c key=value` pairs
        rest = rest[2:]
    return rest[0] if rest else ""


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run one allow-listed, read-only git subcommand without a shell."""
    exe = shutil.which("git")
    if exe is None:
        raise UsageError("git was not found on PATH")
    sub = _subcommand(args)
    if sub not in ALLOWED_GIT_SUBCOMMANDS:
        raise UsageError(f"internal error: git subcommand not allowed: {sub!r}")
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    return subprocess.run(
        [exe, "--literal-pathspecs", "-c", "core.quotepath=off", *args],
        cwd=str(cwd), capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS,
        check=False, env=env,
    )


def repo_root(start: Path) -> Path:
    r = git(start, "rev-parse", "--show-toplevel")
    if r.returncode != 0:
        raise UsageError("not inside a git repository")
    return Path(r.stdout.strip())


# --------------------------------------------------------------------------------------
# Validation (mirrors validate_coverage.py, which does the same with Pydantic)
# --------------------------------------------------------------------------------------

def repo_relative(value: object) -> str | None:
    """Normalise to a forward-slash repo-relative path, or None if it is unsafe."""
    if not isinstance(value, str) or not value or "\x00" in value:
        return None
    text = value.replace("\\", "/")
    if PurePosixPath(text).is_absolute() or PureWindowsPath(value).is_absolute() or re.match(r"^[A-Za-z]:", text):
        return None
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def validate_entry(e: object, index: int) -> tuple[dict | None, list[str]]:
    errs: list[str] = []
    if not isinstance(e, dict):
        return None, [f"entry {index}: must be an object"]
    label = e.get("id") if isinstance(e.get("id"), str) else f"#{index}"
    missing = [k for k in REQUIRED if k not in e]
    if missing:
        errs.append(f"{label}: missing fields {missing}")
    unknown = sorted(set(e) - set(REQUIRED) - set(OPTIONAL))
    if unknown:
        errs.append(f"{label}: unknown fields {unknown} (typo?)")
    if errs:
        return None, errs
    for key in ("id", "property", "tool"):
        if not isinstance(e[key], str) or not e[key].strip():
            errs.append(f"{label}: '{key}' must be a non-empty string")
    if isinstance(e["id"], str) and not ID_RE.fullmatch(e["id"]):
        errs.append(f"{label}: 'id' may only contain letters, digits, '_', '.', '-'")
    art = repo_relative(e["artifact"])
    if art is None:
        errs.append(f"{label}: 'artifact' must be a repository-relative path without '..'")
    covers_raw = e["covers"]
    covers: list[str] = []
    if not isinstance(covers_raw, list) or not covers_raw:
        errs.append(f"{label}: 'covers' must be a non-empty list of paths")
    else:
        for c in covers_raw:
            norm = repo_relative(c)
            if norm is None:
                errs.append(f"{label}: covers entry {c!r} must be a repository-relative path without '..'")
            else:
                covers.append(norm)
    sc = e["synced_commit"]
    if not isinstance(sc, str) or not (sc.strip().upper() == UNSYNCED or SHA_RE.fullmatch(sc.strip())):
        errs.append(f"{label}: 'synced_commit' must be '{UNSYNCED}' or a hex commit hash (7 to 64 characters)")
    if errs:
        return None, errs
    return {**e, "artifact": art, "covers": covers, "synced_commit": sc.strip()}, []


def load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise UsageError(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise UsageError("coverage file needs an 'entries' list")
    if "version" in data and data["version"] != 1:
        raise UsageError(f"unsupported coverage file version: {data['version']!r}")
    return data


# --------------------------------------------------------------------------------------
# Git queries
# --------------------------------------------------------------------------------------

def commit_exists(root: Path, commit: str) -> bool:
    return git(root, "cat-file", "-e", f"{commit}^{{commit}}").returncode == 0


def tracked_in_head(root: Path, paths: list[str]) -> set[str]:
    """Paths that exist in the HEAD tree (ignored/untracked files are excluded)."""
    r = git(root, "ls-tree", "-r", "--name-only", "-z", "HEAD", "--", *paths)
    if r.returncode != 0:
        raise GitError(f"git ls-tree failed: {r.stderr.strip() or r.returncode}")
    return {p for p in r.stdout.split("\0") if p}


def dirty_paths(root: Path, paths: list[str]) -> list[str]:
    """Paths with staged, unstaged or untracked changes. Renames report both names."""
    r = git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all", "--", *paths)
    if r.returncode != 0:
        raise GitError(f"git status failed: {r.stderr.strip() or r.returncode}")
    records = r.stdout.split("\0")
    out: list[str] = []
    i = 0
    while i < len(records):
        rec = records[i]
        i += 1
        if len(rec) < 4:
            continue
        xy, name = rec[:2], rec[3:]
        out.append(name)
        if "R" in xy or "C" in xy:
            if i < len(records) and records[i]:
                out.append(records[i])  # original path of the rename or copy
            i += 1
    return sorted(set(out))


def changed_since(root: Path, commit: str, paths: list[str]) -> tuple[list[str], str | None]:
    """Files among `paths` that differ from `commit`, committed or not. Second item is an error."""
    if not commit_exists(root, commit):
        return [], f"commit {commit[:12]} not found (shallow clone? use fetch-depth: 0)"
    d = git(root, "diff", "--name-only", "--no-renames", "-z", commit, "HEAD", "--", *paths)
    if d.returncode != 0:
        return [], f"git diff failed: {d.stderr.strip()}"
    files = {x for x in d.stdout.split("\0") if x}
    try:
        files.update(dirty_paths(root, paths))
    except GitError as e:
        return [], str(e)
    return sorted(files), None


# --------------------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------------------

def mark_synced(root: Path, path: Path, data: dict, ids: list[str]) -> int:
    head_result = git(root, "rev-parse", "HEAD")
    head = head_result.stdout.strip()
    if head_result.returncode != 0 or not head:
        detail = head_result.stderr.strip() or "repository has no commits yet"
        print(f"error: cannot resolve HEAD: {detail}", file=sys.stderr)
        return 2
    by_id = {e.get("id"): e for e in data["entries"] if isinstance(e, dict)}
    for eid in ids:
        raw = by_id.get(eid)
        if raw is None:
            print(f"error: no entry with id '{eid}'", file=sys.stderr)
            return 2
        entry, errs = validate_entry(raw, 0)
        if entry is None:
            print("\n".join(errs), file=sys.stderr)
            return 2
        targets = [*entry["covers"], entry["artifact"]]
        absent = [t for t in targets if not (root / t).exists()]
        if absent:
            print(f"refused: '{eid}' references missing path(s): {absent}", file=sys.stderr)
            return 1
        try:
            in_head = tracked_in_head(root, targets)
        except GitError as e:
            print(f"refused: cannot verify committed targets for '{eid}': {e}", file=sys.stderr)
            return 1
        uncommitted = [t for t in targets if t not in in_head]
        if uncommitted:
            print(f"refused: '{eid}' has path(s) not present in HEAD: {uncommitted}", file=sys.stderr)
            return 1
        try:
            dirty = dirty_paths(root, targets)
        except GitError as e:
            print(f"refused: cannot verify worktree status for '{eid}': {e}", file=sys.stderr)
            return 1
        if dirty:
            print(f"refused: '{eid}' has uncommitted changes in covered files or the proof; commit first:\n  "
                  + "\n  ".join(dirty), file=sys.stderr)
            return 1
        raw["synced_commit"] = head
        print(f"{eid}: synced_commit -> {head[:12]}")
    payload = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".coverage-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
    return 0


def check(root: Path, data: dict, warn_only: bool, strict_artifacts: bool) -> int:
    problems = 0
    seen: set[str] = set()
    for idx, raw in enumerate(data["entries"]):
        entry, errs = validate_entry(raw, idx)
        if entry is None:
            for msg in errs:
                print(f"PROBLEM {msg}")
            problems += 1
            continue
        eid = entry["id"]
        if eid in seen:
            print(f"PROBLEM {eid}: duplicate id")
            problems += 1
            continue
        seen.add(eid)

        gone = [c for c in entry["covers"] if not (root / c).exists()]
        if gone:
            print(f"PROBLEM {eid}: covered path(s) no longer exist: {gone}")
            problems += 1
            continue
        if not (root / entry["artifact"]).exists():
            print(f"PROBLEM {eid}: proof artifact does not exist: {entry['artifact']}")
            problems += 1
            continue

        commit = entry["synced_commit"]
        if commit.upper() == UNSYNCED:
            print(f"STALE   {eid}: never synced (set after confirming the proof matches the code)")
            problems += 1
            continue

        files, err = changed_since(root, commit, entry["covers"])
        if err:
            print(f"PROBLEM {eid}: {err}")
            problems += 1
            continue
        if files:
            print(f"STALE   {eid}: covered code changed since {commit[:12]}: {', '.join(files)}")
            problems += 1
            continue

        art_files, art_err = changed_since(root, commit, [entry["artifact"]])
        if art_err:
            print(f"PROBLEM {eid}: {art_err}")
            problems += 1
            continue
        if art_files:
            tag = "STALE  " if strict_artifacts else "REVIEW "
            print(f"{tag} {eid}: proof artifact changed since {commit[:12]} "
                  f"({entry['artifact']}); re-run the prover and the audit, then --mark-synced {eid}")
            if strict_artifacts:
                problems += 1
            continue
        print(f"ok      {eid}: covered code unchanged since {commit[:12]}")

    if problems:
        print(f"\n{problems} entr{'y needs' if problems == 1 else 'ies need'} review. Re-check the model/proof against the "
              "changed code, update it if needed, then run --mark-synced <id>.")
        return 0 if warn_only else 1
    print("\nAll verification entries are in sync with the code.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):
            # Best effort only: redirected or captured streams may not support
            # reconfigure. Failing to widen error handling must not abort the check.
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", help="coverage file (default: <repo root>/verification/coverage.json)")
    ap.add_argument("--warn-only", action="store_true")
    ap.add_argument("--strict-artifacts", action="store_true",
                    help="fail when a proof artifact changed since its synced commit")
    ap.add_argument("--mark-synced", nargs="+", metavar="ID")
    args = ap.parse_args(argv)

    try:
        root = repo_root(Path.cwd())
        path = Path(args.file) if args.file else root / "verification" / "coverage.json"
        data = load(path)
        if args.mark_synced:
            return mark_synced(root, path, data, args.mark_synced)
        return check(root, data, args.warn_only, args.strict_artifacts)
    except UsageError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired:
        print("error: git timed out", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())