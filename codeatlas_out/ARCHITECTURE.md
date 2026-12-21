# Architecture report: NiriZan

Generated 2026-12-13 17:45 UTC at commit `0018bc9`

## Snapshot

| Metric | Value |
|---|---|
| Tracked files | 229 |
| Analyzed source files | 104 |
| Lines of code | 23,038 |
| Components (grouping depth 1) | 5 |
| Component dependency cycles | 0 |
| File level dependency cycles | 0 |
| Test LOC to source LOC | 1.69 (49 test files) |

**Detected stack:** NumPy (numerics), Pydantic (validation), pytest (tests)

## Languages

| Language | Files | LOC | Share |
|---|---|---|---|
| Python | 100 | 22,892 | 99.4% |
| JavaScript | 2 | 118 | 0.5% |
| Shell | 2 | 28 | 0.1% |

```mermaid
pie showData title Lines of code by language
  "Python" : 22892
  "JavaScript" : 118
  "Shell" : 28
```

**Non-source files:** .md (73), .yml (21), .ipynb (16), .json (3), .yaml (2), (none) (2), .prof (2), .cff (1), .ps1 (1), .toml (1), .txt (1)

## System diagram

Each box is a component. Arrows point from a component to the components it imports. Numbers on arrows are the count of file level imports. Red arrows are part of a dependency cycle. Colors show layers: blue is foundation (depends on nothing else), then green, amber, and rose toward the top of the stack.

```mermaid
flowchart TD
  n0["nirizan<br/>47 files, 6.5k LOC"]
  n1["(root)<br/>1 files, 1.2k LOC"]
  n2[".github<br/>4 files, 805 LOC"]
  n3["examples<br/>1 files, 73 LOC"]
  n4["console<br/>2 files, 28 LOC"]
  n3 -->|4| n0
  classDef lv0 fill:#dbeafe,stroke:#1d4ed8,color:#0f172a
  classDef lv1 fill:#dcfce7,stroke:#15803d,color:#0f172a
  classDef lv2 fill:#fef3c7,stroke:#b45309,color:#0f172a
  classDef lv3 fill:#ffe4e6,stroke:#be123c,color:#0f172a
  class n0 lv0
  class n1 lv0
  class n2 lv0
  class n3 lv1
  class n4 lv0
```

## External dependencies

```mermaid
flowchart LR
  c0["nirizan"]
  c1["(root)"]
  c2[".github"]
  c3["examples"]
  c4["console"]
  x0(["pydantic"])
  x1(["numpy"])
  x2(["opentelemetry"])
  x3(["yaml"])
  x4(["pytest"])
  x5(["scipy"])
  c0 -.-> x0
  c0 -.-> x1
  c0 -.-> x2
  c0 -.-> x5
  c1 -.-> x0
  c2 -.-> x0
  c2 -.-> x3
  c2 -.-> x4
```

| Package | Files using it |
|---|---|
| `pydantic` | 18 |
| `numpy` | 7 |
| `opentelemetry` | 2 |
| `yaml` | 1 |
| `pytest` | 1 |
| `scipy` | 1 |

## Dependency layers

- Layer 1 (top): `examples`
- Layer 0 (foundation): `nirizan`, `(root)`, `.github`, `console`

## Components

| Component | Files | LOC | Fan-in | Fan-out | Instability | Layer |
|---|---|---|---|---|---|---|
| `nirizan` | 47 | 6,508 | 1 | 0 | 0.00 | 0 |
| `(root)` | 1 | 1,151 | 0 | 0 | 0.00 | 0 |
| `.github` | 4 | 805 | 0 | 0 | 0.00 | 0 |
| `examples` | 1 | 73 | 0 | 1 | 1.00 | 1 |
| `console` | 2 | 28 | 0 | 0 | 0.00 | 0 |

Instability = fan-out / (fan-in + fan-out). Near 0 means many components rely on it, so changes are risky. Near 1 means it depends on others and is cheap to change.

## Component details

### `nirizan`

_Centralized statistical utilities for NiriZan metrics, regression, and gates._

- Size: 47 files, 6,508 LOC (Python 100%)
- Depends on: nothing else in this repo
- Used by: `examples`
- External packages: `pydantic`, `numpy`, `opentelemetry`, `scipy`
- Key file `src/nirizan/_logging.py` (imported by 17) [get_logger, NiriZanFormatter, enable_logging, set_log_level]
- Key file `src/nirizan/instrumentation/spans.py` (imported by 15) [SpanKind, Span, Trace]
- Key file `src/nirizan/metrics/stats.py` (imported by 7) [validate_scores, validate_score_matrix, cohens_d, bootstrap_delta_ci]: Centralized statistical utilities for NiriZan metrics, regression, and gates.

### `(root)`

_codeatlas: analyze any codebase and generate architecture docs and diagrams._

- Size: 1 files, 1,151 LOC (Python 100%)
- Depends on: nothing else in this repo
- Used by: no other component
- External packages: `pydantic`
- Key file `codeatlas.py` (imported by 0) [AnalyzeConfig, RawImport, Symbol, ParseResult]: codeatlas: analyze any codebase and generate architecture docs and diagrams.

### `.github`

_Non-invasive profiling driver for NiriZan._

- Size: 4 files, 805 LOC (Python 100%)
- Depends on: nothing else in this repo
- Used by: no other component
- External packages: `pydantic`, `yaml`, `pytest`
- Key file `.github/scripts/profile_runner.py` (imported by 0) [FuncRow, ModuleReport, discover_modules, collect_defs]: Non-invasive profiling driver for NiriZan.
- Key file `.github/scripts/gen_dependency_graph.py` (imported by 0) [ModuleInfo, discover_files, module_dotted_name, parse_module]: Generate docs/dependency-graph.md from a static scan of the source tree.
- Key file `.github/scripts/virustotal_scan.py` (imported by 0) [get_file_sha256, make_vt_request, poll_analysis, scan_file]

### `examples`

- Size: 1 files, 73 LOC (Python 100%)
- Depends on: `nirizan`
- Used by: no other component
- Key file `examples/rag_pipeline_demo/main.py` (imported by 0) [retrieve_context, generate_response, run_rag_pipeline, main]

### `console`

- Size: 2 files, 28 LOC (Shell 100%)
- Depends on: nothing else in this repo
- Used by: no other component
- Key file `console/linux/run-security-tests.sh` (imported by 0)
- Key file `console/macOS/run-security-tests.sh` (imported by 0)

## Entry points

| File | Detected via |
|---|---|
| `.github/scripts/check_zenodo_metadata.py` | __main__ guard |
| `.github/scripts/gen_dependency_graph.py` | __main__ guard |
| `.github/scripts/profile_runner.py` | __main__ guard |
| `.github/scripts/virustotal_scan.py` | __main__ guard |
| `codeatlas.py` | __main__ guard |
| `examples/rag_pipeline_demo/main.py` | __main__ guard |

## Dependency cycles

No component level cycles. The component graph is a clean DAG.

## Hotspots

Score = complexity x log2(2 + commits in the last year). Complexity is exact (AST) for Python and a keyword count for other languages, so compare within a language.

| File | LOC | Complexity | Commits | Imported by | Score |
|---|---|---|---|---|---|
| `src/nirizan/instrumentation/otel/from_otel.py` | 1362 | 233 | 32 | 0 | 1185.4 |
| `codeatlas.py` | 1151 | 379 | 0 | 0 | 379.0 |
| `src/nirizan/instrumentation/otel/to_otel.py` | 442 | 71 | 18 | 0 | 306.9 |
| `src/nirizan/storage/trace_repository.py` | 393 | 36 | 16 | 1 | 150.1 |
| `.github/scripts/profile_runner.py` | 330 | 67 | 2 | 0 | 134.0 |
| `.github/scripts/gen_dependency_graph.py` | 247 | 53 | 3 | 0 | 123.1 |
| `src/nirizan/metrics/stats.py` | 497 | 51 | 2 | 7 | 102.0 |
| `src/nirizan/regression/multivariate.py` | 547 | 43 | 1 | 2 | 68.2 |
| `src/nirizan/storage/models.py` | 166 | 16 | 16 | 5 | 66.7 |
| `src/nirizan/instrumentation/otel/semconv.py` | 242 | 16 | 13 | 3 | 62.5 |

## Largest files

| File | LOC |
|---|---|
| `tests/instrumentation/otel/test_from_otel.py` | 2,731 |
| `src/nirizan/instrumentation/otel/from_otel.py` | 1,362 |
| `tests/instrumentation/otel/test_to_otel.py` | 1,285 |
| `codeatlas.py` | 1,151 |
| `tests/regression/test_multivariate.py` | 1,124 |
| `tests/trust/test_attribution.py` | 775 |
| `tests/storage/test_trace_repository_timestamps.py` | 763 |
| `tests/instrumentation/otel/test_conversion_roundtrip_isolation.py` | 762 |
| `tests/integration/test_end_to_end.py` | 630 |
| `tests/metrics/test_stats.py` | 608 |

## Manifests

| File | Kind | Name | Declared dependencies |
|---|---|---|---|
| `pyproject.toml` | python | nirizan | 3 |

---
Generated by codeatlas. Import resolution is static and best effort: dynamic imports, reflection, and path aliases beyond `@/` are not followed.
