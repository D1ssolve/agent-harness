# Registered jobs

[Documentation](../README.md) · [Executor profiles](../integrations/executors.md) · [Hermes and OmO](../integrations/hermes.md)

Use `run` when CommitVerdict should start an operator-provisioned job. If you already have a commit or patch, use [external verification](../project/VERIFICATION.md) instead. It needs no executor.

## Try a job without a model

From the CommitVerdict source checkout, with Python 3.11+, Git and a working Go SDK on PATH, create a disposable arithmetic project. The fixture uses a deterministic local editor and review command. It checks a Go function whose original body subtracts instead of adding.

```sh
control=$(mktemp -d "${TMPDIR:-/tmp}/commitverdict.XXXXXXXX")
python3 -I commitverdict/controller/demo.py --control "$control" --name sum
python3 -m commitverdict run sum --control "$control" --request-id first-sum
```

Expect `status` of `accepted` with a `commit`, a private `worktree` and a `run_id`. The generated job uses a v1 receipt. Repeating the last command attaches to the same run. Keep the directory until you finish inspection. This example uses the host and does not call a provider.

## Provision a real job

Keep `CONTROL/jobs/NAME.json` private and outside the target. A job name uses 1–64 letters, digits, underscores or hyphens. The operator owns the following settings.

- `repo` is an absolute path. `allowed_paths` lists permitted relative filenames.
- Choose one [registered executor](../integrations/executors.md) or `routes` containing named executable argument arrays. Commands use absolute executable paths.
- Configure `gates`, optional `conditional_gates` and a distinct `reviewer`. Give the job `max_attempts`, `step_seconds` and `total_seconds`.
- For v2 add the [verification contract](../reference/policy.md). Match the registered executor task or native baseline task exactly to `verification.spec.goal`. The interactive v2 task must also match the registered criteria and scope. The in-place `current` worktree is a separate mode.

## Run and recover

```sh
commitverdict run NAME --control /absolute/private/control --request-id ticket-123
```

Request keys are 1–80 letters, digits, underscores or hyphens. Save the run ID. A retransmission with the same key uses the saved job snapshot. Changing an interactive task or workflow under a used key can cause `request_id_contract_conflict`. Use a fresh key for a changed job.

The CLI waits for the summary. For longer jobs use the [stdio server](../integrations/mcp.md) and its `job_start`, `job_status`, `job_cancel` and `job_resume` tools. Inspect `CONTROL/runs/RUN_ID/run/state.json` privately. Resume an interrupted job using its original ID. Honor terminal cancellation and exhaustion.

## Retries and cost

Retryable jobs start each candidate from the same base, rerun applicable checks and retain the original deadline. The controller can pass up to twelve recent operator-approved examples in `COMMITVERDICT_COUNTEREXAMPLES`. Move a confirmed case into the trusted test suite if future jobs should enforce it. Direct CLI adapters allow one attempt. External `verify` also evaluates one change.

Optional `max_cost_usd` and `max_tokens_by_role` govern admission to subsequent calls. Incomplete usage can block another dispatch when limits apply. A running request can cross the threshold. Use [usage reports](evaluation.md) for observed totals and [receipt diagnostics](../reference/receipts.md) for the final decision.
