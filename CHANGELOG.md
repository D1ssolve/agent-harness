# CommitVerdict releases

## 1.2.0 · Release candidate (not yet published)

- Unify confinement on local pinned-image Docker. Reject former Bubblewrap profiles and host runtime mounts with a migration error, rather than fall back to bare execution.
- Run managed offline workers in disposable writable copies; import only allowed regular-file changes, then validate the committed diff. Gates and independent review get separate read-only copies with private step data and bounded scratch.
- Preserve native proposal/no-tool provider adapters, counterexample feedback for verified failures, bounded receipts, and exact-SHA external calibration. Add a strict named test contract for trusted non-Go adapters and permit reviewed regression drafts from named Docker failures. The Docker supervisor retains the run lock through container teardown.
- Replace the former Linux isolation CI job with real Docker managed/external/recorded-proposal parity tests. Operator must update any required branch-protection check name without removing protection before the replacement succeeds.

## 1.1.1 · Merged (not published)

- Operator-controlled bounded executable temporary storage for native compiler/test processes in read-only Docker verifiers; existing default stays unchanged.
- Optional named Go JSON test evidence rejects missing, skipped, unexpected, or contradictory results. Only the expected named test failure can satisfy Docker calibration; build and launch failures cannot.
- Reconcile the public evidence with the merged 1.1.0 CI and scoped Go/WASM live trial; earlier receipts require fresh verification for 1.1.1.

## 1.1.0 · Merged (not published)

- Traceable Markdown specification drafts with source line coverage, explicit unmapped material, strict coverage mode and additional operator review prompts.
- Draft reviewed regression rules from trusted negative external receipts; no automatic activation or disclosure of hidden test output.
- Bounded recursive counterexample-guided search with shared budget and preservation of earlier invariants; reproducible synthetic CLI scenario.
- Board-oriented pre/post revision guard and per-attempt observed/unknown usage with state-bound optional operator interventions.
- Reproducible scoped Z3/Lean and FsCheck/Stryker.NET calibration, transparent engineering method map and evidence boundaries.
- Advance the engine version so earlier approval digests and accepted receipts cannot be reused as current evidence.

## 1.0.1 · Previous public release candidate (not published)

- Rename the public package and CLI to CommitVerdict; operator environment variables use COMMITVERDICT_ and the engine version changes to invalidate old approval digests.
- Improve first-run onboarding and add a compact, optional demo summary. JSON output remains the default.
- Include the observed candidate and accepted SHAs in the demo report.
- Add a PR integration checklist and a package-preview build that checks and tests the wheel and source distribution without publishing.

## 1.0.0 · 2026-12-29

Unpublished predecessor, Axios 1.0.0, a local verifier for Git changes. The original release history is retained; no PyPI release was made.

- Verify a commit or a patch from any author using a trusted profile. Keep the original checkout intact.
- Connect requirements to checks through invariants, import shared rules and export a JSON-LD graph.
- Choose Standard, Advanced or Critical admission. Require isolated checks, an independent mutation gate and operator approval at Critical risk.
- Audit a receipt against the expected input and policy. Calibrate a check with a defective commit and a passing reference.
- Use the same verification core from the `commitverdict` command, [Python](docs/reference/python.md) or a [CI runner](docs/integrations/ci.md).
- Run registered jobs with bounded retries, optional agents and separate review. Explore failure cases offline with `commitverdict demo` and `commitverdict evaluate interlocks`.

See the [operator handbook](docs/README.md), [validation scope](docs/project/PROGRESS.md) and [roadmap](docs/project/ROADMAP.md).
