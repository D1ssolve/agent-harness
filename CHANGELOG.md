# Axiom

## Unreleased

* Reorganised the [operator handbook](docs/README.md) around verifying changes, running jobs and reading evidence. The [experiment index](docs/evaluations/README.md) links to the original prototype records.

## 1.0.0 · 2026-12-29

* Renamed the project from agent-harness to Axiom. Use the local distribution axiom-engineering. The public command is `axiom` or `python3 -m axiom`. Update scripts before switching environments. Existing job profiles and MCP integration remain available. The zsh loader now resolves the checkout from the sourced file. If you move a checkout, update its source line in .zshrc.
* Added independent commit and patch verification, registered CLI execution and five reproducible mutation controls. No model is required for external verification.
* Added opt-in v2 policies, risk admission, review cases, checks linked to invariants, JSON-LD export and receipts with explicit evidence gaps. Existing jobs without verification retain the v1 format.
* Added bounded counterexample feedback, finite synthesis and an example profile with optional Z3 and Lean 4 checks.
* Added a pinned project registry, explicit coverage requirements, normalized results, calibration against control commits, and offline receipt audit. Critical profiles require distinct acceptance and mutation gates.
* Added an offline demo, a CI check script and an optional TRX and mutation report adapter. Operator-supplied suites and runtime isolation remain necessary.
* See the [migration and examples](docs/project/VERIFICATION.md) and [P&ID](docs/architecture/PID.md).
