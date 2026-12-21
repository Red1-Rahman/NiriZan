# /// script
# requires-python = ">=3.11"
# dependencies = ["pydantic>=2.5"]
# ///
"""codeatlas: analyze any codebase and generate architecture docs and diagrams.

Usage:
    uv run codeatlas.py /path/to/repo
    uv run codeatlas.py . -o docs/architecture --format md json mmd dot
    python codeatlas.py . --exclude "data/*" --depth 2 --no-churn

What it does:
    1. Discovers files (git ls-files when available, directory walk otherwise)
    2. Counts LOC per language, collapses bulk data directories into a summary
    3. Extracts imports (Python via AST, JS/TS, Go, Rust, Java/Kotlin, C/C++, Ruby via regex)
    4. Resolves imports to internal files and external packages
    5. Groups files into components and builds a dependency graph
    6. Finds cycles (Tarjan SCC), dependency layers, coupling metrics, hotspots
    7. Writes ARCHITECTURE.md (with Mermaid diagrams), report.json, .mmd and .dot files

Output files:
    ARCHITECTURE.md   human readable report with diagrams
    report.json       full machine readable report (validated Pydantic model)
    components.mmd    Mermaid component diagram (paste into mermaid.live)
    components.dot    Graphviz DOT graph
"""

from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import math
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

LANGS: dict[str, str] = {
    ".py": "Python",
    ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript",
    ".vue": "Vue", ".svelte": "Svelte",
    ".go": "Go",
    ".rs": "Rust",
    ".java": "Java",
    ".kt": "Kotlin",
    ".c": "C", ".h": "C/C++ Header",
    ".cc": "C++", ".cpp": "C++", ".hpp": "C++",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".sh": "Shell",
    ".sql": "SQL",
    ".html": "HTML", ".css": "CSS", ".scss": "SCSS",
}

COMMENT_PREFIXES: dict[str, tuple[str, ...]] = {
    "Python": ("#",), "Ruby": ("#",), "Shell": ("#",), "SQL": ("--",),
    "HTML": ("<!--",),
}
CSTYLE = ("//", "/*", "*")

JS_LANGS = {"JavaScript", "TypeScript", "Vue", "Svelte"}
C_LANGS = {"C", "C++", "C/C++ Header"}
JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte")
NODE_BUILTINS = {
    "fs", "path", "os", "http", "https", "crypto", "url", "util", "events",
    "stream", "child_process", "assert", "buffer", "zlib", "net", "readline",
}

DEFAULT_IGNORE_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build",
    "target", ".next", ".tox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    ".idea", ".vscode", "vendor", ".gradle", "coverage", ".cache", ".turbo",
}
DEFAULT_EXCLUDES = [
    "*.min.js", "*.min.css", "*.lock", "package-lock.json", "*.map", "*.snap",
    "*_pb2.py", "*.pb.go", "*.generated.*",
]
CONTAINER_DIRS = {"src", "lib", "app", "apps", "packages", "pkg", "internal", "cmd", "source"}

TEST_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|e2e)/"
    r"|(^|/)test_[^/]*\.py$|_test\.(py|go)$|\.(test|spec)\.[jt]sx?$|(^|/)conftest\.py$"
)

FRAMEWORK_HINTS: dict[str, str] = {
    "fastapi": "FastAPI (web)", "flask": "Flask (web)", "django": "Django (web)",
    "pydantic": "Pydantic (validation)", "sqlalchemy": "SQLAlchemy (ORM)",
    "pandas": "pandas (data)", "numpy": "NumPy (numerics)", "torch": "PyTorch (ML)",
    "tensorflow": "TensorFlow (ML)", "pytest": "pytest (tests)", "celery": "Celery (tasks)",
    "react": "React (UI)", "next": "Next.js (web)", "vue": "Vue (UI)", "svelte": "Svelte (UI)",
    "express": "Express (web)", "vite": "Vite (build)", "jest": "Jest (tests)",
    "vitest": "Vitest (tests)", "typescript": "TypeScript", "tailwindcss": "Tailwind CSS",
    "gin": "Gin (web)", "tokio": "Tokio (async)", "serde": "serde (serialization)",
    "axum": "Axum (web)", "actix-web": "Actix (web)", "spring-boot": "Spring Boot",
}

STDLIB = frozenset(sys.stdlib_module_names)


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class AnalyzeConfig(BaseModel):
    """Settings for one analysis run."""

    root: Path
    exclude: list[str] = Field(default_factory=list)
    include_tests: bool = False
    max_file_kb: int = Field(1024, ge=1)
    max_nodes: int = Field(30, ge=3, le=200)
    depth: int | None = Field(None, ge=1, le=6)
    bulk_threshold: int = Field(100, ge=10)
    churn_days: int = Field(365, ge=0)
    min_edge_weight: int = Field(1, ge=1)

    @field_validator("root")
    @classmethod
    def _root_must_be_dir(cls, v: Path) -> Path:
        v = v.expanduser().resolve()
        if not v.is_dir():
            raise ValueError(f"not a directory: {v}")
        return v


class RawImport(BaseModel):
    model_config = ConfigDict(frozen=True)

    spec: str
    level: int = 0
    names: tuple[str, ...] = ()
    kind: Literal["import", "mod", "ext", "rel"] = "import"


class Symbol(BaseModel):
    name: str
    kind: Literal["class", "function"]
    line: int


class ParseResult(BaseModel):
    raw: list[RawImport] = Field(default_factory=list)
    complexity: int = 0
    is_entry: bool = False
    entry_reason: str = ""
    symbols: list[Symbol] = Field(default_factory=list)
    summary: str = ""
    declared: str = ""


class FileInfo(BaseModel):
    path: str
    language: str
    loc: int
    blank: int = 0
    comments: int = 0
    size_bytes: int = 0
    is_test: bool = False
    is_entrypoint: bool = False
    entry_reason: str = ""
    complexity: int = 0
    summary: str = ""
    symbols: list[Symbol] = Field(default_factory=list)
    internal_deps: list[str] = Field(default_factory=list)
    external_deps: list[str] = Field(default_factory=list)
    churn: int = 0
    fan_in: int = 0
    component: str = ""


class LanguageStat(BaseModel):
    language: str
    files: int
    loc: int


class Component(BaseModel):
    name: str
    files: int
    loc: int
    languages: dict[str, int]
    depends_on: list[str] = Field(default_factory=list)
    used_by: list[str] = Field(default_factory=list)
    instability: float = 0.0
    level: int = 0
    in_cycle: bool = False
    key_files: list[str] = Field(default_factory=list)
    externals: list[str] = Field(default_factory=list)
    purpose: str = ""

    @property
    def fan_in(self) -> int:
        return len(self.used_by)

    @property
    def fan_out(self) -> int:
        return len(self.depends_on)


class DepEdge(BaseModel):
    source: str
    target: str
    weight: int
    in_cycle: bool = False


class Hotspot(BaseModel):
    path: str
    loc: int
    complexity: int
    churn: int
    fan_in: int
    score: float


class Manifest(BaseModel):
    kind: str
    path: str
    name: str = ""
    dependencies: list[str] = Field(default_factory=list)
    scripts: dict[str, str] = Field(default_factory=dict)


class TestSummary(BaseModel):
    files: int = 0
    loc: int = 0
    source_loc: int = 0

    @property
    def ratio(self) -> float:
        return self.loc / self.source_loc if self.source_loc else 0.0


class Report(BaseModel):
    name: str
    generated_at: str
    commit: str | None = None
    total_tracked_files: int
    analyzed_files: int
    total_loc: int
    languages: list[LanguageStat]
    components: list[Component]
    edges: list[DepEdge]
    component_cycles: list[list[str]]
    file_cycles: list[list[str]]
    entrypoints: dict[str, str]
    external_deps: dict[str, int]
    hotspots: list[Hotspot]
    largest_files: list[tuple[str, int]]
    bulk_dirs: dict[str, int]
    other_extensions: dict[str, int]
    skipped_large: list[str]
    manifests: list[Manifest]
    frameworks: list[str]
    tests: TestSummary
    depth_used: int
    max_nodes: int
    files: list[FileInfo] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Subprocess helper
# ---------------------------------------------------------------------------


def run_command(args: list[str], cwd: Path, timeout: float = 60.0) -> str:
    """Run a command and return stdout.

    Uses subprocess.run instead of select() based streaming, because select()
    does not work on pipes on Windows. Output here is small (git file lists),
    so real time streaming is not needed.
    """
    proc = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"{' '.join(args)} failed ({proc.returncode}): {proc.stderr.strip()}")
    return proc.stdout


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------

BRANCH_NODES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler,
    ast.IfExp, ast.comprehension, ast.match_case,
)
GENERIC_BRANCH = re.compile(r"\b(?:if|for|while|case|catch|except|elif|when)\b|&&|\|\|")

JS_IMPORT = re.compile(
    r"""(?:import|export)\s+(?:[\w*{},$][^'"]*?\bfrom\s+)?['"]([^'"]+)['"]"""
    r"""|require\(\s*['"]([^'"]+)['"]\s*\)"""
    r"""|import\(\s*['"]([^'"]+)['"]\s*\)"""
)
GO_BLOCK = re.compile(r"import\s*\((.*?)\)", re.S)
GO_LINE = re.compile(r'^\s*import\s+(?:[\w.]+\s+)?"([^"]+)"', re.M)
GO_QUOTED = re.compile(r'"([^"]+)"')
RUST_USE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?use\s+([\w:]+)", re.M)
RUST_MOD = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+(\w+)\s*;", re.M)
JAVA_IMPORT = re.compile(r"^\s*import\s+(?:static\s+)?([\w.]+?)(?:\.\*)?\s*;?\s*$", re.M)
JAVA_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)", re.M)
C_INCLUDE = re.compile(r'^\s*#\s*include\s+"([^"]+)"', re.M)
RB_REL = re.compile(r"""^\s*require_relative\s+['"]([^'"]+)['"]""", re.M)
RB_REQ = re.compile(r"""^\s*require\s+['"]([\w\-/]+)['"]""", re.M)


def _is_main_guard(test: ast.expr) -> bool:
    return (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Name)
        and test.left.id == "__name__"
        and len(test.comparators) == 1
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.Eq)
        and isinstance(test.comparators[0], ast.Constant)
        and test.comparators[0].value == "__main__"
    )


def parse_python(text: str, path: str) -> ParseResult:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return ParseResult()
    res = ParseResult()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            res.raw.extend(RawImport(spec=a.name) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            res.raw.append(
                RawImport(spec=node.module or "", level=node.level,
                          names=tuple(a.name for a in node.names))
            )
        elif isinstance(node, BRANCH_NODES):
            res.complexity += 1
        elif isinstance(node, ast.BoolOp):
            res.complexity += len(node.values) - 1
    for node in tree.body:
        if isinstance(node, ast.If) and _is_main_guard(node.test):
            res.is_entry, res.entry_reason = True, "__main__ guard"
        elif isinstance(node, ast.ClassDef) and not node.name.startswith("_"):
            res.symbols.append(Symbol(name=node.name, kind="class", line=node.lineno))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_"):
            res.symbols.append(Symbol(name=node.name, kind="function", line=node.lineno))
    res.symbols = res.symbols[:12]
    if path.endswith("__main__.py"):
        res.is_entry, res.entry_reason = True, "__main__.py"
    doc = ast.get_docstring(tree)
    if doc:
        res.summary = doc.strip().splitlines()[0][:140]
    return res


def parse_js(text: str, path: str) -> ParseResult:
    res = ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))
    for m in JS_IMPORT.finditer(text):
        spec = m.group(1) or m.group(2) or m.group(3)
        if spec:
            res.raw.append(RawImport(spec=spec))
    return res


def parse_go(text: str, path: str) -> ParseResult:
    res = ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))
    specs: list[str] = GO_LINE.findall(text)
    for block in GO_BLOCK.findall(text):
        specs.extend(GO_QUOTED.findall(block))
    res.raw = [RawImport(spec=s) for s in specs]
    if re.search(r"^package\s+main\b", text, re.M) and re.search(r"^func\s+main\(", text, re.M):
        res.is_entry, res.entry_reason = True, "func main"
    return res


def parse_rust(text: str, path: str) -> ParseResult:
    res = ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))
    for spec in RUST_USE.findall(text):
        first = spec.split("::")[0]
        if first == "crate":
            res.raw.append(RawImport(spec=spec[len("crate::"):]))
        elif first in {"self", "super"}:
            res.raw.append(RawImport(spec=spec, kind="rel"))
        elif first not in {"std", "core", "alloc"}:
            res.raw.append(RawImport(spec=first, kind="ext"))
    for name in RUST_MOD.findall(text):
        res.raw.append(RawImport(spec=name, kind="mod"))
    if path.endswith("main.rs"):
        res.is_entry, res.entry_reason = True, "main.rs"
    return res


def parse_java(text: str, path: str) -> ParseResult:
    res = ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))
    res.raw = [RawImport(spec=s) for s in JAVA_IMPORT.findall(text)]
    pkg = JAVA_PACKAGE.search(text)
    if pkg:
        stem = PurePosixPath(path).stem
        res.declared = f"{pkg.group(1)}.{stem}"
    if re.search(r"static\s+void\s+main\s*\(|^\s*fun\s+main\s*\(", text, re.M):
        res.is_entry, res.entry_reason = True, "main method"
    return res


def parse_c(text: str, path: str) -> ParseResult:
    res = ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))
    res.raw = [RawImport(spec=s) for s in C_INCLUDE.findall(text)]
    if re.search(r"^\s*int\s+main\s*\(", text, re.M):
        res.is_entry, res.entry_reason = True, "int main"
    return res


def parse_ruby(text: str, path: str) -> ParseResult:
    res = ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))
    res.raw = [RawImport(spec=s, kind="mod") for s in RB_REL.findall(text)]
    res.raw += [RawImport(spec=s.split("/")[0], kind="ext") for s in RB_REQ.findall(text)]
    return res


def parse_generic(text: str, path: str) -> ParseResult:
    return ParseResult(complexity=len(GENERIC_BRANCH.findall(text)))


def parse_file(lang: str, path: str, text: str) -> ParseResult:
    if lang == "Python":
        return parse_python(text, path)
    if lang in JS_LANGS:
        return parse_js(text, path)
    if lang == "Go":
        return parse_go(text, path)
    if lang == "Rust":
        return parse_rust(text, path)
    if lang in {"Java", "Kotlin"}:
        return parse_java(text, path)
    if lang in C_LANGS:
        return parse_c(text, path)
    if lang == "Ruby":
        return parse_ruby(text, path)
    return parse_generic(text, path)


def count_lines(text: str, lang: str) -> tuple[int, int, int]:
    prefixes = COMMENT_PREFIXES.get(lang, CSTYLE)
    loc = blank = comments = 0
    for line in text.splitlines():
        s = line.strip()
        if not s:
            blank += 1
        elif s.startswith(prefixes):
            comments += 1
        else:
            loc += 1
    return loc, blank, comments


# ---------------------------------------------------------------------------
# Graph algorithms
# ---------------------------------------------------------------------------


def tarjan_scc(nodes: list[str], adj: dict[str, list[str]]) -> list[list[str]]:
    """Iterative Tarjan. Returns SCCs in reverse topological order (sinks first)."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    result: list[list[str]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(adj.get(root, ())))]
        while work:
            v, it = work[-1]
            descended = False
            for w in it:
                if w not in index:
                    index[w] = low[w] = counter
                    counter += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, iter(adj.get(w, ()))))
                    descended = True
                    break
                if w in on_stack:
                    low[v] = min(low[v], index[w])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[v])
            if low[v] == index[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == v:
                        break
                result.append(comp)
    return result


# ---------------------------------------------------------------------------
# Analyzer
# ---------------------------------------------------------------------------


def _glob_dir_match(ancestor: str, pattern: str) -> bool:
    """Match a directory ancestor against a trailing-slash exclude pattern."""
    if fnmatch.fnmatch(ancestor, pattern):
        return True
    if pattern.startswith("**/") and fnmatch.fnmatch(ancestor, pattern[3:]):
        return True
    if "/" not in pattern:
        return any(fnmatch.fnmatch(seg, pattern) for seg in ancestor.split("/"))
    return False


class Analyzer:
    def __init__(self, cfg: AnalyzeConfig) -> None:
        self.cfg = cfg
        self.root = cfg.root
        self.files: set[str] = set()
        self.py_mod: dict[str, str] = {}
        self.py_alias: dict[str, str | None] = {}
        self.py_parts: dict[str, list[str]] = {}
        self.fqn: dict[str, str] = {}
        self.java_pkgs: set[str] = set()
        self.dirs: dict[str, list[str]] = defaultdict(list)
        self.by_base: dict[str, list[str]] = defaultdict(list)
        self.go_module = ""

    # -- discovery ---------------------------------------------------------

    def _excluded(self, rel: str) -> bool:
        ancestors = rel.split("/")[:-1]
        if any(seg in DEFAULT_IGNORE_DIRS for seg in ancestors):
            return True
        base = rel.rsplit("/", 1)[-1]
        for pat in DEFAULT_EXCLUDES + self.cfg.exclude:
            if pat.endswith("/"):
                dir_pat = pat.rstrip("/")
                if not dir_pat:
                    continue
                if any(
                    _glob_dir_match("/".join(ancestors[:i]), dir_pat)
                    for i in range(1, len(ancestors) + 1)
                ):
                    return True
            elif fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(base, pat):
                return True
        return False

    def _safe_path(self, rel: str) -> Path | None:
        """Resolve `rel` inside the analyzed root, or None if it escapes via a symlink."""
        candidate = self.root / rel
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        if resolved != self.root and self.root not in resolved.parents:
            return None
        return resolved

    def _walk(self) -> list[str]:
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if d not in DEFAULT_IGNORE_DIRS]
            for fn in filenames:
                full = Path(dirpath) / fn
                out.append(full.relative_to(self.root).as_posix())
        return out

    def discover(self) -> tuple[list[str], int]:
        paths: list[str] | None = None
        try:
            out = run_command(
                ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], self.root
            )
            paths = [p for p in out.split("\0") if p]
        except (RuntimeError, FileNotFoundError, subprocess.TimeoutExpired):
            paths = None
        if paths is None:
            paths = self._walk()
        total = len(paths)
        keep: set[str] = set()
        for p in paths:
            if self._excluded(p):
                continue
            resolved = self._safe_path(p)
            if resolved is None or not resolved.is_file():
                continue
            keep.add(p)
        return sorted(keep), total

    def _git_extra(self) -> tuple[str | None, Counter[str]]:
        commit: str | None = None
        churn: Counter[str] = Counter()
        try:
            commit = run_command(["git", "rev-parse", "--short", "HEAD"], self.root).strip() or None
        except (RuntimeError, FileNotFoundError, subprocess.TimeoutExpired):
            return None, churn
        if self.cfg.churn_days > 0:
            try:
                out = run_command(
                    ["git", "log", f"--since={self.cfg.churn_days} days ago", "--name-only",
                     "--pretty=format:", "--no-renames", "--relative"],
                    self.root, timeout=90,
                )
                churn.update(line.strip() for line in out.splitlines() if line.strip())
            except (RuntimeError, subprocess.TimeoutExpired):
                # Churn is optional enrichment; a git log failure (shallow
                # clone, timeout, missing history) leaves the counter empty.
                pass
        return commit, churn

    def _read(self, rel: str) -> str | None:
        p = self._safe_path(rel)
        if p is None:
            return None
        if p.stat().st_size > self.cfg.max_file_kb * 1024:
            return None
        data = p.read_bytes()
        if b"\0" in data[:8192]:
            return None
        return data.decode("utf-8", errors="replace")

    # -- manifests ---------------------------------------------------------

    def read_manifests(self) -> list[Manifest]:
        out: list[Manifest] = []

        def rd(name: str) -> str | None:
            if name not in self.files:
                return None
            p = self._safe_path(name)
            return p.read_text(encoding="utf-8", errors="replace") if p is not None else None

        def script_target(value: object) -> str | None:
            """Normalize a script entry to its target string (Poetry allows tables)."""
            if isinstance(value, str):
                return value
            if isinstance(value, dict):
                for key in ("reference", "callable"):
                    target = value.get(key)
                    if isinstance(target, str):
                        return target
            return None

        txt = rd("pyproject.toml")
        if txt:
            try:
                data = tomllib.loads(txt)
                proj = data.get("project", {})
                poetry = data.get("tool", {}).get("poetry", {})
                deps = []
                for d in proj.get("dependencies", []):
                    m = re.match(r"[A-Za-z0-9_.\-]+", d)
                    if m:
                        deps.append(m.group(0).lower())
                deps += [k.lower() for k in poetry.get("dependencies", {}) if k.lower() != "python"]
                poetry_scripts = poetry.get("scripts", {})
                project_scripts = proj.get("scripts", {})
                raw_scripts = {
                    **(poetry_scripts if isinstance(poetry_scripts, dict) else {}),
                    **(project_scripts if isinstance(project_scripts, dict) else {}),
                }
                scripts: dict[str, str] = {}
                for name, value in raw_scripts.items():
                    target = script_target(value)
                    if isinstance(name, str) and target is not None:
                        scripts[name] = target
                out.append(Manifest(kind="python", path="pyproject.toml",
                                    name=proj.get("name") or poetry.get("name", ""),
                                    dependencies=sorted(set(deps)), scripts=scripts))
            except tomllib.TOMLDecodeError:
                # Malformed pyproject.toml: skip this manifest instead of
                # failing the whole scan; other manifests are still useful.
                pass
        txt = rd("package.json")
        if txt:
            try:
                data = json.loads(txt)
                scripts: dict[str, str] = {}
                if isinstance(data.get("bin"), str):
                    scripts[data.get("name", "bin")] = data["bin"]
                elif isinstance(data.get("bin"), dict):
                    scripts.update(data["bin"])
                if data.get("main"):
                    scripts["main"] = data["main"]
                deps = sorted({*data.get("dependencies", {}), *data.get("devDependencies", {})})
                out.append(Manifest(kind="node", path="package.json", name=data.get("name", ""),
                                    dependencies=deps, scripts=scripts))
            except json.JSONDecodeError:
                # Malformed package.json: skip this manifest and keep scanning.
                pass
        txt = rd("Cargo.toml")
        if txt:
            try:
                data = tomllib.loads(txt)
                out.append(Manifest(kind="rust", path="Cargo.toml",
                                    name=data.get("package", {}).get("name", ""),
                                    dependencies=sorted(data.get("dependencies", {}))))
            except tomllib.TOMLDecodeError:
                # Malformed Cargo.toml: skip this manifest and keep scanning.
                pass
        txt = rd("go.mod")
        if txt:
            m = re.search(r"^module\s+(\S+)", txt, re.M)
            self.go_module = m.group(1) if m else ""
            out.append(Manifest(kind="go", path="go.mod", name=self.go_module))
        txt = rd("requirements.txt")
        if txt:
            deps = []
            for line in txt.splitlines():
                m = re.match(r"[A-Za-z0-9_.\-]+", line.strip())
                if m and not line.strip().startswith(("#", "-")):
                    deps.append(m.group(0).lower())
            out.append(Manifest(kind="python-requirements", path="requirements.txt",
                                dependencies=sorted(set(deps))))
        return out

    # -- indexes and resolution -------------------------------------------

    def _build_indexes(self, infos: dict[str, FileInfo], declared: dict[str, str]) -> None:
        for path, info in infos.items():
            parent = posixpath.dirname(path)
            if info.language == "Go" and not path.endswith("_test.go"):
                self.dirs[parent or "."].append(path)
            if info.language in C_LANGS:
                self.by_base[posixpath.basename(path)].append(path)
            if path in declared and declared[path]:
                fq = declared[path]
                self.fqn[fq] = path
                self.java_pkgs.add(fq.rsplit(".", 1)[0])
            if info.language == "Python":
                parts = self._py_module_parts(path)
                self.py_parts[path] = parts
                self.py_mod.setdefault(".".join(parts), path)
                full = [p for p in PurePosixPath(path).with_suffix("").parts if p != "__init__"]
                for i in range(len(full)):
                    key = ".".join(full[i:])
                    if key in self.py_alias and self.py_alias[key] != path:
                        self.py_alias[key] = None
                    else:
                        self.py_alias[key] = path

    def _py_module_parts(self, path: str) -> list[str]:
        p = PurePosixPath(path)
        top: PurePosixPath | None = None
        for d in p.parents:
            if d == PurePosixPath("."):
                break
            if f"{d.as_posix()}/__init__.py" in self.files:
                top = d
            else:
                break
        rel = p.parts[len(top.parent.parts):] if top else (p.name,)
        parts = list(rel)
        parts[-1] = PurePosixPath(parts[-1]).stem
        return [x for x in parts if x != "__init__"]

    def _py_exact(self, parts: list[str]) -> str | None:
        key = ".".join(parts)
        return self.py_mod.get(key) or self.py_alias.get(key)

    def _py_prefix(self, parts: list[str]) -> str | None:
        for n in range(len(parts), 0, -1):
            hit = self._py_exact(parts[:n])
            if hit:
                return hit
        return None

    def _resolve_python(self, path: str, raw: RawImport) -> tuple[list[str], str | None]:
        hits: list[str] = []
        if raw.level:
            pkg = list(self.py_parts.get(path, []))
            if not path.endswith("__init__.py"):
                pkg = pkg[:-1]
            up = raw.level - 1
            if up > len(pkg):
                return [], None
            base = pkg[: len(pkg) - up]
            mod = base + (raw.spec.split(".") if raw.spec else [])
        else:
            mod = raw.spec.split(".") if raw.spec else []
        if not mod and not raw.names:
            return [], None
        resolved = [(n, self._py_exact(mod + [n])) for n in raw.names if n != "*"]
        hits = [h for _, h in resolved if h]
        if mod and (not hits or any(h is None for _, h in resolved)):
            h = self._py_prefix(mod)
            if h:
                hits.append(h)
        hits = [h for h in dict.fromkeys(hits) if h != path]
        if hits or raw.level:
            return hits, None
        top = mod[0] if mod else ""
        if not top or top in STDLIB:
            return [], None
        return [], top

    def _resolve_js(self, path: str, spec: str) -> tuple[list[str], str | None]:
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        elif spec.startswith(("@/", "~/")):
            parts = path.split("/")
            src_idx = parts.index("src") if "src" in parts[:-1] else -1
            prefix = "/".join(parts[: src_idx + 1]) if src_idx >= 0 else "src"
            base = f"{prefix}/{spec[2:]}"
        else:
            if spec.startswith("node:") or spec in NODE_BUILTINS:
                return [], None
            name = "/".join(spec.split("/")[:2]) if spec.startswith("@") else spec.split("/")[0]
            return [], name
        if base.startswith(".."):
            return [], None
        stem, ext = posixpath.splitext(base)
        cands = [base]
        if ext in (".js", ".jsx", ".mjs", ".cjs"):
            cands += [stem + e for e in (".ts", ".tsx")]
        cands += [base + e for e in JS_EXTS]
        cands += [f"{base}/index{e}" for e in JS_EXTS]
        for c in cands:
            if c in self.files and c != path:
                return [c], None
        return [], None

    def _resolve_go(self, path: str, spec: str) -> tuple[list[str], str | None]:
        if self.go_module and (spec == self.go_module or spec.startswith(self.go_module + "/")):
            rel = spec[len(self.go_module):].lstrip("/") or "."
            return [f for f in self.dirs.get(rel, []) if f != path][:25], None
        parts = spec.split("/")
        if "." not in parts[0]:
            return [], None
        return [], "/".join(parts[:3])

    def _rust_module_dir(self, path: str) -> str:
        d = posixpath.dirname(path)
        stem = posixpath.splitext(posixpath.basename(path))[0]
        return d if stem in ("mod", "lib", "main") else posixpath.join(d, stem)

    def _resolve_rust(self, path: str, raw: RawImport) -> tuple[list[str], str | None]:
        d = posixpath.dirname(path)
        if raw.kind == "mod":
            stem = posixpath.splitext(posixpath.basename(path))[0]
            bases = [d] if stem in ("mod", "lib", "main") else [posixpath.join(d, stem), d]
            for b in bases:
                for c in (f"{b}/{raw.spec}.rs", f"{b}/{raw.spec}/mod.rs"):
                    if c in self.files:
                        return [c], None
            return [], None
        segs = raw.spec.split("::")
        if raw.kind == "rel":
            base_dir = self._rust_module_dir(path)
            while segs and segs[0] in ("self", "super"):
                if segs[0] == "super":
                    base_dir = posixpath.dirname(base_dir)
                segs = segs[1:]
            for n in range(len(segs), 0, -1):
                base = posixpath.normpath(posixpath.join(base_dir or ".", *segs[:n]))
                if base.startswith(".."):
                    return [], None
                for c in (f"{base}.rs", f"{base}/mod.rs"):
                    if c in self.files and c != path:
                        return [c], None
            return [], None
        parts = path.split("/")
        idx = max((i for i, p in enumerate(parts[:-1]) if p == "src"), default=-1)
        src_dir = "/".join(parts[: idx + 1]) if idx >= 0 else d
        for n in range(len(segs), 0, -1):
            base = f"{src_dir}/{'/'.join(segs[:n])}"
            for c in (f"{base}.rs", f"{base}/mod.rs"):
                if c in self.files and c != path:
                    return [c], None
        return [], None

    def _resolve_java(self, spec: str) -> tuple[list[str], str | None]:
        parts = spec.split(".")
        for n in range(len(parts), 1, -1):
            hit = self.fqn.get(".".join(parts[:n]))
            if hit:
                return [hit], None
        if any(".".join(parts[:n]) in self.java_pkgs for n in range(1, len(parts) + 1)):
            return [], None
        if spec.startswith(("java.", "javax.", "kotlin.", "kotlinx.", "android.")):
            return [], None
        return [], ".".join(parts[:2])

    def _resolve_c(self, path: str, spec: str) -> tuple[list[str], str | None]:
        cand = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        if cand in self.files and cand != path:
            return [cand], None
        for c in sorted(self.by_base.get(posixpath.basename(spec), [])):
            if (c == spec or c.endswith("/" + spec)) and c != path:
                return [c], None
        return [], None

    def _resolve_ruby(self, path: str, raw: RawImport) -> tuple[list[str], str | None]:
        if raw.kind == "ext":
            return [], raw.spec
        c = posixpath.normpath(posixpath.join(posixpath.dirname(path), raw.spec))
        for cand in (c, c + ".rb"):
            if cand in self.files and cand != path:
                return [cand], None
        return [], None

    def resolve(self, info: FileInfo, raw: RawImport) -> tuple[list[str], str | None]:
        if raw.kind == "ext":
            return [], raw.spec
        lang, path = info.language, info.path
        if lang == "Python":
            return self._resolve_python(path, raw)
        if lang in JS_LANGS:
            return self._resolve_js(path, raw.spec)
        if lang == "Go":
            return self._resolve_go(path, raw.spec)
        if lang == "Rust":
            return self._resolve_rust(path, raw)
        if lang in {"Java", "Kotlin"}:
            return self._resolve_java(raw.spec)
        if lang in C_LANGS:
            return self._resolve_c(path, raw.spec)
        if lang == "Ruby":
            return self._resolve_ruby(path, raw)
        return [], None

    # -- components --------------------------------------------------------

    @staticmethod
    def _dir_parts(path: str) -> list[str]:
        parent = list(PurePosixPath(path).parent.parts)
        return [p for i, p in enumerate(parent) if not (i < 2 and p.lower() in CONTAINER_DIRS)]

    def _pick_depth(self, paths: list[str]) -> int:
        if self.cfg.depth:
            return self.cfg.depth
        for d in range(1, 5):
            names = {"/".join(self._dir_parts(p)[:d]) or "(root)" for p in paths}
            if len(names) >= 5:
                return d
        return 4

    # -- main --------------------------------------------------------------

    def run(self) -> Report:
        cfg = self.cfg
        rels, total_tracked = self.discover()
        self.files = set(rels)
        manifests = self.read_manifests()
        commit, churn = self._git_extra()

        infos: dict[str, FileInfo] = {}
        parsed: dict[str, ParseResult] = {}
        declared: dict[str, str] = {}
        other_ext: Counter[str] = Counter()
        other_dirs: Counter[str] = Counter()
        skipped: list[str] = []

        for rel in rels:
            ext = PurePosixPath(rel).suffix.lower()
            lang = LANGS.get(ext)
            if lang is None:
                other_ext[ext or "(none)"] += 1
                other_dirs["/".join(PurePosixPath(rel).parent.parts[:2]) or "."] += 1
                continue
            text = self._read(rel)
            if text is None:
                skipped.append(rel)
                continue
            res = parse_file(lang, rel, text)
            loc, blank, comments = count_lines(text, lang)
            infos[rel] = FileInfo(
                path=rel, language=lang, loc=loc, blank=blank, comments=comments,
                size_bytes=len(text.encode("utf-8", errors="ignore")),
                is_test=bool(TEST_RE.search(rel)), is_entrypoint=res.is_entry,
                entry_reason=res.entry_reason, complexity=res.complexity,
                summary=res.summary, symbols=res.symbols, churn=churn.get(rel, 0),
            )
            parsed[rel] = res
            declared[rel] = res.declared

        self._build_indexes(infos, declared)

        # Resolve imports
        for path, info in infos.items():
            deps: list[str] = []
            exts: set[str] = set()
            for raw in parsed[path].raw:
                internal, ext_name = self.resolve(info, raw)
                deps.extend(internal)
                if ext_name:
                    exts.add(ext_name)
            info.internal_deps = sorted(dict.fromkeys(deps))
            info.external_deps = sorted(exts)

        # Manifest based entry points
        for m in manifests:
            for target in m.scripts.values():
                if m.kind == "python" and ":" in target:
                    hit = self._py_prefix(target.split(":")[0].split("."))
                    if hit and hit in infos:
                        infos[hit].is_entrypoint = True
                        infos[hit].entry_reason = infos[hit].entry_reason or "pyproject script"
                elif m.kind == "node":
                    norm = posixpath.normpath(target)
                    if norm in infos:
                        infos[norm].is_entrypoint = True
                        infos[norm].entry_reason = infos[norm].entry_reason or "package.json"

        # Graph scope
        graph_files = [f for f in infos.values() if cfg.include_tests or not f.is_test]
        gset = {f.path for f in graph_files}
        file_adj = {f.path: [d for d in f.internal_deps if d in gset] for f in graph_files}
        fan_in: Counter[str] = Counter()
        for dsts in file_adj.values():
            fan_in.update(dsts)
        for f in infos.values():
            f.fan_in = fan_in.get(f.path, 0)

        file_sccs = tarjan_scc(sorted(gset), file_adj)
        file_cycles = sorted(
            (sorted(s) for s in file_sccs if len(s) > 1), key=lambda s: (-len(s), s[0])
        )

        # Components
        depth = self._pick_depth([f.path for f in graph_files]) if graph_files else 1
        for f in graph_files:
            f.component = "/".join(self._dir_parts(f.path)[:depth]) or "(root)"
        members: dict[str, list[FileInfo]] = defaultdict(list)
        for f in graph_files:
            members[f.component].append(f)

        edge_w: Counter[tuple[str, str]] = Counter()
        comp_ext: dict[str, Counter[str]] = defaultdict(Counter)
        for f in graph_files:
            for d in file_adj[f.path]:
                tgt = infos[d].component
                if tgt != f.component:
                    edge_w[(f.component, tgt)] += 1
            comp_ext[f.component].update(f.external_deps)

        comp_adj: dict[str, list[str]] = defaultdict(list)
        for (s, t) in edge_w:
            comp_adj[s].append(t)
        comp_names = sorted(members)
        sccs = tarjan_scc(comp_names, comp_adj)
        scc_of = {n: i for i, comp in enumerate(sccs) for n in comp}
        level: dict[int, int] = {}
        for i, comp in enumerate(sccs):  # sinks first
            succ = {scc_of[t] for n in comp for t in comp_adj.get(n, []) if scc_of[t] != i}
            level[i] = 0 if not succ else 1 + max(level[j] for j in succ)

        components: list[Component] = []
        for name, fl in members.items():
            deps_out = sorted({t for (s, t) in edge_w if s == name})
            deps_in = sorted({s for (s, t) in edge_w if t == name})
            ca, ce = len(deps_in), len(deps_out)
            langs: Counter[str] = Counter()
            for f in fl:
                langs[f.language] += f.loc
            key = sorted(fl, key=lambda f: (-f.fan_in, -f.loc))
            purpose = next((f.summary for f in key if f.summary), "")
            components.append(Component(
                name=name, files=len(fl), loc=sum(f.loc for f in fl), languages=dict(langs),
                depends_on=deps_out, used_by=deps_in,
                instability=round(ce / (ca + ce), 2) if (ca + ce) else 0.0,
                level=level[scc_of[name]], in_cycle=len(sccs[scc_of[name]]) > 1,
                key_files=[f.path for f in key[:3]],
                externals=[n for n, _ in comp_ext[name].most_common(6)], purpose=purpose,
            ))
        components.sort(key=lambda c: -c.loc)
        edges = [
            DepEdge(source=s, target=t, weight=w, in_cycle=scc_of[s] == scc_of[t] and len(sccs[scc_of[s]]) > 1)
            for (s, t), w in sorted(edge_w.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        comp_cycles = sorted((sorted(s) for s in sccs if len(s) > 1), key=lambda s: (-len(s), s[0]))

        # Stats
        lang_loc: Counter[str] = Counter()
        lang_files: Counter[str] = Counter()
        for f in infos.values():
            lang_loc[f.language] += f.loc
            lang_files[f.language] += 1
        languages = [
            LanguageStat(language=lang, files=lang_files[lang], loc=n)
            for lang, n in lang_loc.most_common()
        ]

        ext_total: Counter[str] = Counter()
        for f in graph_files:
            ext_total.update(f.external_deps)

        def score(f: FileInfo) -> float:
            return f.complexity * math.log2(2 + f.churn)

        hot = sorted((f for f in graph_files if f.complexity > 0), key=score, reverse=True)[:10]
        hotspots = [Hotspot(path=f.path, loc=f.loc, complexity=f.complexity, churn=f.churn,
                            fan_in=f.fan_in, score=round(score(f), 1)) for f in hot]

        tests = TestSummary(
            files=sum(1 for f in infos.values() if f.is_test),
            loc=sum(f.loc for f in infos.values() if f.is_test),
            source_loc=sum(f.loc for f in infos.values() if not f.is_test),
        )
        declared_deps = {d for m in manifests for d in m.dependencies}
        seen = declared_deps | set(ext_total)
        frameworks = sorted({FRAMEWORK_HINTS[d] for d in seen if d in FRAMEWORK_HINTS})
        bulk = {k: v for k, v in other_dirs.most_common() if v >= cfg.bulk_threshold}

        return Report(
            name=self.root.name, generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
            commit=commit, total_tracked_files=total_tracked, analyzed_files=len(infos),
            total_loc=sum(f.loc for f in infos.values()), languages=languages,
            components=components, edges=edges, component_cycles=comp_cycles,
            file_cycles=file_cycles,
            entrypoints={f.path: f.entry_reason for f in infos.values() if f.is_entrypoint and not f.is_test},
            external_deps=dict(ext_total.most_common(25)), hotspots=hotspots,
            largest_files=sorted(((f.path, f.loc) for f in infos.values()), key=lambda x: -x[1])[:10],
            bulk_dirs=bulk, other_extensions=dict(other_ext.most_common(12)),
            skipped_large=skipped[:20], manifests=manifests, frameworks=frameworks, tests=tests,
            depth_used=depth, max_nodes=cfg.max_nodes,
            files=sorted(infos.values(), key=lambda f: f.path),
        )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def fmt_num(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _label(s: str) -> str:
    return s.replace('"', "'").replace("<", "(").replace(">", ")")


def _dot_quote(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    def esc(c: object) -> str:
        return str(c).replace("|", "\\|")

    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(esc(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def select_components(rep: Report, min_weight: int = 1) -> tuple[list[Component], list[DepEdge]]:
    kept = rep.components[: rep.max_nodes]
    names = {c.name for c in kept}
    edges = [e for e in rep.edges if e.source in names and e.target in names and e.weight >= min_weight]
    return kept, edges


def mermaid_components(rep: Report, min_weight: int = 1) -> str:
    kept, edges = select_components(rep, min_weight)
    if not kept:
        return "flowchart TD\n  empty[\"No analyzable source files\"]"
    ids = {c.name: f"n{i}" for i, c in enumerate(kept)}
    lines = ["flowchart TD"]
    for c in kept:
        lines.append(f'  {ids[c.name]}["{_label(c.name)}<br/>{c.files} files, {fmt_num(c.loc)} LOC"]')
    cycle_idx: list[int] = []
    for i, e in enumerate(edges):
        arrow = f"-->|{e.weight}|" if e.weight > 1 else "-->"
        lines.append(f"  {ids[e.source]} {arrow} {ids[e.target]}")
        if e.in_cycle:
            cycle_idx.append(i)
    lines += [
        "  classDef lv0 fill:#dbeafe,stroke:#1d4ed8,color:#0f172a",
        "  classDef lv1 fill:#dcfce7,stroke:#15803d,color:#0f172a",
        "  classDef lv2 fill:#fef3c7,stroke:#b45309,color:#0f172a",
        "  classDef lv3 fill:#ffe4e6,stroke:#be123c,color:#0f172a",
    ]
    for c in kept:
        lines.append(f"  class {ids[c.name]} lv{min(c.level, 3)}")
    if cycle_idx:
        lines.append(f"  linkStyle {','.join(map(str, cycle_idx))} stroke:#dc2626,stroke-width:2px")
    return "\n".join(lines)


def mermaid_externals(rep: Report) -> str | None:
    kept, _ = select_components(rep)
    top = list(rep.external_deps)[:8]
    if not top or not kept:
        return None
    cid = {c.name: f"c{i}" for i, c in enumerate(kept)}
    xid = {n: f"x{i}" for i, n in enumerate(top)}
    lines = ["flowchart LR"]
    for c in kept:
        lines.append(f'  {cid[c.name]}["{_label(c.name)}"]')
    for n in top:
        lines.append(f'  {xid[n]}(["{_label(n)}"])')
    for c in kept:
        for n in c.externals:
            if n in xid:
                lines.append(f"  {cid[c.name]} -.-> {xid[n]}")
    return "\n".join(lines)


def mermaid_pie(rep: Report) -> str | None:
    if not rep.languages:
        return None
    top, rest = rep.languages[:7], rep.languages[7:]
    lines = ["pie showData title Lines of code by language"]
    lines += [f'  "{_label(lang.language)}" : {lang.loc}' for lang in top if lang.loc]
    if rest and sum(lang.loc for lang in rest):
        lines.append(f'  "Other" : {sum(lang.loc for lang in rest)}')
    return "\n".join(lines)


def render_dot(rep: Report, min_weight: int = 1) -> str:
    kept, edges = select_components(rep, min_weight)
    lines = ["digraph architecture {", "  rankdir=LR;", '  node [shape=box, style="rounded,filled", fillcolor="#dbeafe"];']
    for c in kept:
        name = _dot_quote(c.name)
        lines.append(f'  "{name}" [label="{name}\\n{c.files} files, {fmt_num(c.loc)} LOC"];')
    for e in edges:
        color = ', color="#dc2626"' if e.in_cycle else ""
        lines.append(f'  "{_dot_quote(e.source)}" -> "{_dot_quote(e.target)}" [label="{e.weight}"{color}];')
    lines.append("}")
    return "\n".join(lines)


def render_markdown(rep: Report, min_weight: int = 1) -> str:
    out: list[str] = []
    w = out.append
    w(f"# Architecture report: {rep.name}\n")
    meta = f"Generated {rep.generated_at}"
    if rep.commit:
        meta += f" at commit `{rep.commit}`"
    w(meta + "\n")

    w("## Snapshot\n")
    n_cycles = len(rep.component_cycles)
    w(md_table(["Metric", "Value"], [
        ["Tracked files", f"{rep.total_tracked_files}"],
        ["Analyzed source files", f"{rep.analyzed_files}"],
        ["Lines of code", f"{rep.total_loc:,}"],
        [f"Components (grouping depth {rep.depth_used})", f"{len(rep.components)}"],
        ["Component dependency cycles", f"{n_cycles}"],
        ["File level dependency cycles", f"{len(rep.file_cycles)}"],
        ["Test LOC to source LOC", f"{rep.tests.ratio:.2f} ({rep.tests.files} test files)"],
    ]))
    w("")
    if rep.frameworks:
        w("**Detected stack:** " + ", ".join(rep.frameworks) + "\n")

    w("## Languages\n")
    w(md_table(["Language", "Files", "LOC", "Share"], [
        [lang.language, str(lang.files), f"{lang.loc:,}",
         f"{100 * lang.loc / rep.total_loc:.1f}%" if rep.total_loc else "0%"]
        for lang in rep.languages
    ]))
    pie = mermaid_pie(rep)
    if pie:
        w("\n```mermaid\n" + pie + "\n```\n")
    if rep.bulk_dirs or rep.other_extensions:
        w("**Non-source files:** " + ", ".join(f"{k} ({v})" for k, v in rep.other_extensions.items()))
    if rep.bulk_dirs:
        w("\n**Bulk data directories collapsed from analysis:** "
          + ", ".join(f"`{k}` ({v} files)" for k, v in rep.bulk_dirs.items()))
    w("")

    kept, _ = select_components(rep, min_weight)
    w("## System diagram\n")
    w("Each box is a component. Arrows point from a component to the components it imports. "
      "Numbers on arrows are the count of file level imports. Red arrows are part of a dependency cycle. "
      "Colors show layers: blue is foundation (depends on nothing else), then green, amber, and rose "
      "toward the top of the stack.\n")
    w("```mermaid\n" + mermaid_components(rep, min_weight) + "\n```\n")
    if len(rep.components) > len(kept):
        w(f"_{len(rep.components) - len(kept)} smaller components are omitted from the diagram. "
          "Raise `--max-nodes` to show more._\n")

    ext_diag = mermaid_externals(rep)
    if ext_diag:
        w("## External dependencies\n")
        w("```mermaid\n" + ext_diag + "\n```\n")
        w(md_table(["Package", "Files using it"], [[f"`{k}`", str(v)] for k, v in list(rep.external_deps.items())[:15]]))
        w("")

    w("## Dependency layers\n")
    by_level: dict[int, list[str]] = defaultdict(list)
    for c in rep.components:
        by_level[c.level].append(c.name)
    for lv in sorted(by_level, reverse=True):
        tag = " (foundation)" if lv == 0 else (" (top)" if lv == max(by_level) else "")
        w(f"- Layer {lv}{tag}: " + ", ".join(f"`{n}`" for n in by_level[lv]))
    w("")

    w("## Components\n")
    w(md_table(
        ["Component", "Files", "LOC", "Fan-in", "Fan-out", "Instability", "Layer"],
        [[f"`{c.name}`", str(c.files), f"{c.loc:,}", str(c.fan_in), str(c.fan_out),
          f"{c.instability:.2f}", str(c.level)] for c in rep.components],
    ))
    w("\nInstability = fan-out / (fan-in + fan-out). Near 0 means many components rely on it, so "
      "changes are risky. Near 1 means it depends on others and is cheap to change.\n")

    w("## Component details\n")
    infos = {f.path: f for f in rep.files}
    for c in rep.components[: max(rep.max_nodes, 15)]:
        w(f"### `{c.name}`\n")
        if c.purpose:
            w(f"_{c.purpose}_\n")
        langs = ", ".join(f"{k} {100 * v // max(c.loc, 1)}%" for k, v in sorted(c.languages.items(), key=lambda kv: -kv[1])[:3])
        w(f"- Size: {c.files} files, {c.loc:,} LOC ({langs})")
        w("- Depends on: " + (", ".join(f"`{d}`" for d in c.depends_on) or "nothing else in this repo"))
        w("- Used by: " + (", ".join(f"`{d}`" for d in c.used_by) or "no other component"))
        if c.externals:
            w("- External packages: " + ", ".join(f"`{e}`" for e in c.externals))
        if c.in_cycle:
            w("- Warning: part of a dependency cycle")
        for kf in c.key_files:
            fi = infos.get(kf)
            extra = f": {fi.summary}" if fi and fi.summary else ""
            syms = ""
            if fi and fi.symbols:
                syms = " [" + ", ".join(s.name for s in fi.symbols[:4]) + "]"
            w(f"- Key file `{kf}` (imported by {fi.fan_in if fi else 0}){syms}{extra}")
        w("")

    w("## Entry points\n")
    if rep.entrypoints:
        w(md_table(["File", "Detected via"], [[f"`{p}`", r] for p, r in sorted(rep.entrypoints.items())[:25]]))
    else:
        w("No entry points detected.")
    w("")

    w("## Dependency cycles\n")
    if rep.component_cycles:
        w("Component level:\n")
        for cyc in rep.component_cycles[:10]:
            w("- " + " <-> ".join(f"`{n}`" for n in cyc))
    else:
        w("No component level cycles. The component graph is a clean DAG.")
    if rep.file_cycles:
        w("\nFile level (largest first):\n")
        for cyc in rep.file_cycles[:8]:
            shown = ", ".join(f"`{n}`" for n in cyc[:6]) + (f", and {len(cyc) - 6} more" if len(cyc) > 6 else "")
            w(f"- {len(cyc)} files: {shown}")
    w("")

    w("## Hotspots\n")
    w("Score = complexity x log2(2 + commits in the last year). Complexity is exact (AST) for Python "
      "and a keyword count for other languages, so compare within a language.\n")
    if rep.hotspots:
        w(md_table(["File", "LOC", "Complexity", "Commits", "Imported by", "Score"],
                   [[f"`{h.path}`", str(h.loc), str(h.complexity), str(h.churn), str(h.fan_in), str(h.score)] for h in rep.hotspots]))
    w("")

    w("## Largest files\n")
    w(md_table(["File", "LOC"], [[f"`{p}`", f"{n:,}"] for p, n in rep.largest_files]))
    w("")

    if rep.manifests:
        w("## Manifests\n")
        w(md_table(["File", "Kind", "Name", "Declared dependencies"],
                   [[f"`{m.path}`", m.kind, m.name or "", str(len(m.dependencies))] for m in rep.manifests]))
        w("")
    if rep.skipped_large:
        w("## Skipped\n")
        w("Files over the size limit (raise `--max-file-kb` to include): " + ", ".join(f"`{p}`" for p in rep.skipped_large) + "\n")

    w("---\nGenerated by codeatlas. Import resolution is static and best effort: dynamic imports, "
      "reflection, and path aliases beyond `@/` are not followed.")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _check_output_dir(out: Path) -> None:
    """Refuse output directories that traverse symlinks (untrusted checkouts)."""
    if out.is_absolute():
        candidates = [out]
    else:
        candidates = []
        current = Path(".")
        for part in out.parts:
            if part in ("", "."):
                continue
            current = current / part
            candidates.append(current)
    for candidate in candidates:
        if candidate.is_symlink():
            raise ValueError(f"refusing to write into symlinked output path: {candidate}")


def _write_output(out: Path, name: str, content: str) -> Path:
    """Write one report file atomically, refusing symlinks and non-files."""
    target = out / name
    if target.is_symlink():
        raise ValueError(f"refusing to overwrite symlink: {target}")
    if target.exists() and not target.is_file():
        raise ValueError(f"not a regular file: {target}")
    fd, tmp = tempfile.mkstemp(dir=str(out), prefix=f".{name}-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp, target)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Analyze a codebase and generate architecture docs.")
    ap.add_argument("root", nargs="?", default=".", help="repository root (default: current directory)")
    ap.add_argument("-o", "--out", default="codeatlas_out", help="output directory")
    ap.add_argument("--format", nargs="+", default=["md", "json", "mmd", "dot"],
                    choices=["md", "json", "mmd", "dot"], help="outputs to write")
    ap.add_argument("--exclude", nargs="*", default=[], help="glob patterns to skip (dir/ for directories)")
    ap.add_argument("--include-tests", action="store_true", help="include test files in the dependency graph")
    ap.add_argument("--depth", type=int, help="component grouping depth (default: auto)")
    ap.add_argument("--max-nodes", type=int, default=30, help="max components drawn in diagrams")
    ap.add_argument("--min-edge-weight", type=int, default=1, help="hide diagram edges lighter than this")
    ap.add_argument("--max-file-kb", type=int, default=1024, help="skip parsing files larger than this")
    ap.add_argument("--bulk-threshold", type=int, default=100, help="files per dir to treat as bulk data")
    ap.add_argument("--no-churn", action="store_true", help="skip git history analysis")
    ap.add_argument("--no-files", action="store_true", help="omit per-file data from report.json")
    args = ap.parse_args(argv)

    try:
        cfg = AnalyzeConfig(
            root=Path(args.root), exclude=args.exclude, include_tests=args.include_tests,
            max_file_kb=args.max_file_kb, max_nodes=args.max_nodes, depth=args.depth,
            bulk_threshold=args.bulk_threshold, churn_days=0 if args.no_churn else 365,
            min_edge_weight=args.min_edge_weight,
        )
    except ValidationError as e:
        print(e, file=sys.stderr)
        return 2

    rep = Analyzer(cfg).run()
    out = Path(args.out)
    try:
        _check_output_dir(out)
        out.mkdir(parents=True, exist_ok=True)
        if out.is_symlink() or not out.is_dir():
            raise ValueError(f"output path is not a real directory: {out}")
        written: list[Path] = []
        if "md" in args.format:
            written.append(_write_output(
                out, "ARCHITECTURE.md", render_markdown(rep, cfg.min_edge_weight)))
        if "json" in args.format:
            data = rep if not args.no_files else rep.model_copy(update={"files": []})
            written.append(_write_output(out, "report.json", data.model_dump_json(indent=2)))
        if "mmd" in args.format:
            written.append(_write_output(
                out, "components.mmd", mermaid_components(rep, cfg.min_edge_weight) + "\n"))
        if "dot" in args.format:
            written.append(_write_output(
                out, "components.dot", render_dot(rep, cfg.min_edge_weight) + "\n"))
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    print(f"tracked files: {rep.total_tracked_files}, analyzed source files: {rep.analyzed_files}, LOC: {rep.total_loc:,}")
    if rep.bulk_dirs:
        print("bulk data dirs collapsed: " + ", ".join(f"{k}={v}" for k, v in rep.bulk_dirs.items()))
    print(f"components: {len(rep.components)} (depth {rep.depth_used}), cycles: {len(rep.component_cycles)} component, {len(rep.file_cycles)} file")
    for p in written:
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
