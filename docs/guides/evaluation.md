# Evaluate checks and compare runs

[Documentation](../README.md) · [Release measurements](../project/PROGRESS.md)

## Test the controller offline

```sh
python3 -m commitverdict evaluate interlocks
python3 -m commitverdict evaluate recursive-cegis
python3 -m commitverdict evaluate list
python3 -m commitverdict evaluate verify
python3 -m commitverdict evaluate run-paired --case page-count
```

`interlocks` uses five intentionally faulty implementations and five references. Its tests exercise duplicate event IDs, stale writes, a partial last page, terminal order states and tenant boundaries. Inspect `metrics.visible_only` and `metrics.controller` separately. A false acceptance admits a known defect. A false rejection blocks a reference. The release fixtures are designed to pass visible examples. Their results cannot estimate production defect rates.

`list` and `verify` inspect the broader synthetic corpus. `run-paired` alternates control order. Omit `--case` to run the full corpus. Use `export` to create a fresh case directory, `run` for deterministic trials and `compare` to pair saved reports by case and fixture. See `commitverdict evaluate COMMAND --help` for arguments.

## Calibrate an individual test

Use the [worked example](../project/VERIFICATION.md). Pick two commits on the same base, a known defect and a reference. `calibrate` must observe `exit_1` from a trusted host test or `docker_test_failed` from a configured named Docker test (see [CI guide](../integrations/ci.md)) from the requested invariant check on the defect, a pass on the reference and an accepted reference. Timeouts, missing tests, earlier failing gates and generic Docker failures do not qualify. A runner that also returns 1 for infrastructure problems can invalidate the experiment.

## Counterexamples and formal checks

`commitverdict demo` uses the bounded search in [synthesis.py](../../commitverdict/synthesis.py). It filters candidates against accumulated examples before asking for a fresh counterexample. A caller can pass the resulting examples into a child search. The caller supplies the search space and verifier. A finite limit can end the search without a solution.

The optional `recursive_refine` helper accepts trusted proposal stages and
named, pure invariant callbacks. Every deeper candidate replays learned
counterexamples and reruns every earlier active invariant as well as its new
invariants; failed branches backtrack with one shared proposal budget and
witness bank. Only the last stage can accept a final candidate. A callback
must raise for inconclusive evidence and must not mutate candidates or
witnesses. The offline command `evaluate recursive-cegis` demonstrates this
on synthetic pagination and idempotency: a proposal satisfying the new
idempotency rule but breaking the earlier page-count rule is rejected.
The CLI reports actual fixture proposals and observations. This is finite
search over operator-provided representations, not arbitrary recursive
synthesis of production code or a new managed-controller execution mode.
[The registry draft](../reference/policy.md#reuse-a-reviewed-regression-across-tasks)
is the separate operator-approved mechanism for reusing a real verification
regression across independently registered profiles.

The [pagination example](../../examples/verification/pages.py) accepts a single decimal digit as its offset. The `examples` mode checks counts 0–16. The `mutation` mode also tests every other decimal offset. The bundled profile uses mutation as its reviewer at Advanced risk. Critical additionally requires separate unconditional acceptance and mutation gates.

To try a solver, provision it in the trusted verification environment. Add an invariant and a distinct gate using the same Python prefix as `minimal`, with one of these argument pairs in place of `examples`.

| Arguments | Passing evidence |
| --- | --- |
| `"z3", "/absolute/path/to/z3"` | The query finds no nonnegative item count violating coverage or minimality. Only `unsat` passes. |
| `"lean", "/absolute/path/to/lean"` | Lean checks the generated theorem over natural numbers using `omega` and exits successfully. |

Both statements concern the stated formula. They do not prove properties of unrelated application code. CommitVerdict does not install these tools. Use the [formal and .NET pilot guide](../../examples/verification/dotnet/README.md) for actual solver calibration and fixed FsCheck/Stryker.NET examples. See the [.NET adapter](../../integrations/dotnet/README.md) for external property and mutation reports.

## Measure model-assisted jobs separately

Use `run-registered --control DIR --manifest FILE` under `commitverdict evaluate` to preview an operator-provisioned comparison. Review the manifest, source data, provider and budget before adding `--execute PLAN_SHA256`. Keep tasks, model version, budget and hidden tests matched. Record missing usage as unknown. `rehearse-go-hybrid` exercises offline evidence only.

- `usage-report --receipt FILE` reads a v1 or v2 receipt or controller state. Add `--hermes-ledger FILE` and an optional `--run-id UUID` for linked Hermes requests. Unlinked activity stays separate.
- `failure-trends --control DIR` groups failures across completed runs. Inspect the examples before changing a rule.
- `skill-suggest --help` describes how to draft an update against a selected skill version and policy. Staging archives a candidate without activating it.

### Account for attempts and human interventions

Pass the **private** controller `state.json` to `usage-report --receipt FILE` to see `controller.attempt_metering`. Starts without a persisted result retain unknown tokens and cost; an observed zero is distinct from missing values. A receipt alone preserves aggregate coverage but cannot recover the missing per-attempt event history. The report does not combine controller and Hermes scopes, infer total provider billing, or count retries as human interventions.

If the operator separately records actual human interventions, provide `--operator-observations FILE`. The file must bind to SHA-256 of the exact final state bytes, and contain only version 1 and nonnegative integer counts for known attempts, for example:

```json
{
  "version": 1,
  "state_sha256": "replace-with-the-final-state-sha256",
  "attempts": [{"attempt": 1, "count": 0}, {"attempt": 2, "count": 1}]
}
```

Define an intervention consistently for both comparison arms (e.g. manually answering an agent question or correcting its proposed task). Include an explicit zero only when observed, not by default. Unrecorded attempts remain unknown; partial totals are not reported as a complete total. Stale, malformed or duplicate records are rejected. Operator-reported counts are observations, not authenticated telemetry. Keep the observation file and controller state in a private evidence directory outside the candidate; no task text or provider secrets are needed.
