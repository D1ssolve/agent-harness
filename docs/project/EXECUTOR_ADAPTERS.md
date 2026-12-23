# Executor adapters: first registered Codex CLI path

The existing controller already has the smallest useful executor contract. Execute a bounded command in the isolated candidate checkout; obtain structured exit/metric evidence; independently verify allowed paths and configured gates. Exit zero from an adapter is **not** an accepted patch. The controller owns accepted commits, rejection, retry policy, cancellation, and budgets. Existing OmO paths retain their existing protocol; common metrics output is now shared by both adapters.

## Registered profile (v1)

The new `executor` field selects a **named, operator-configured** adapter rather than exposing arbitrary argv to the model. Explicitly consent to the particular task and provider before provisioning the profile. Create a dedicated private Codex home, authenticate using the official Codex login workflow, and keep that credential directory outside the repository. Do not copy credentials into the profile JSON or version control.

Example in the private control directory's `jobs/codex-example.json` (replace the placeholders, including the trusted test and review commands):

```json
{
  "repo": "/absolute/path/to/approved/repository",
  "executor": {
    "kind": "codex-cli",
    "binary": "/absolute/path/to/codex",
    "home": "/absolute/path/to/private-dedicated-codex-home",
    "model": "YOUR_AUTHORIZED_MODEL",
    "task": "Implement the explicitly approved task in src/logic.py",
    "allow_cloud_context": true
  },
  "allowed_paths": ["src/logic.py"],
  "gates": [
    {"name": "behavior", "argv": ["/absolute/path/to/trusted-test-runner"]}
  ],
  "reviewer": {
    "name": "independent-check",
    "argv": ["/absolute/path/to/trusted-review-runner"]
  },
  "max_attempts": 1,
  "step_seconds": 120,
  "total_seconds": 300
}
```

Then invoke existing engineering MCP `job_start` with job `codex-example` and a stable request ID; `job_status` reports the selected executor, requested model and verification receipt. `job_cancel` retains controller cancellation. No new orchestration model or routing service. The operator controls test and review commands, never the model. A request reuses the persisted spec, not edited profile contents.

The native CLI uses noninteractive JSONL, ephemeral session, workspace-write sandbox, never-ask approval, explicitly requested model, ignores user config, disables hooks and requests an empty MCP server configuration. These CLI settings are not proof of isolation against system-level managed configuration. Dedicated home is required; a project-local .codex entry is refused rather than executing its config. Shell network is disabled. Scoped write paths are sent in the prompt and enforced on the candidate diff by the controller (not a per-file OS sandbox). Token counts are normalized only when reported by a completed turn; the requested model is not mislabelled as an independently verified actual route, and no price is inferred. Model text and tool logs are not retained as metrics. Unknown, failed, malformed, repeated completion and timeouts are not accepted as candidates. The outer controller owns the process group and deadline.

**Scope:** only separately registered, one-attempt noninteractive tasks. No automatic Codex use in existing bound worktrees, no dynamic conversational workflow or provider fallback yet. This is the native Codex workspace sandbox plus a disposable Git checkout, **not Docker/VM isolation of the agent or isolation against reading arbitrary host paths**. Existing isolated OmO modes remain unchanged. Do not use this first path for adversarial or confidential workspaces needing stronger read isolation. A dedicated authorized profile is necessary for any live Codex request. Docker execution with scoped credentials is a later separate increment.

## Verification

Mock CLI tests exercise the real controller entry point, immutable task snapshot, normalized telemetry, passing independent gates and rejection of out-of-scope changes or failed turns. Native Codex v0.179.0 passed a live registered job on the [pinned public wtui slice](../evaluations/codex-wtui-live.json): one attempt, 20.802 s executor, 4.222 s independent Docker gate, 26.125 s end-to-end, accepted, original source unchanged. CLI reported 66,825 input tokens (62,180 cached), 410 output; no cost report, actual model route not independently verified. Calibration passed (existing tests pass, independent cases reject original and accept the reference). The candidate was disposable and not pushed. This is one result, not proof of equivalent quality or token savings versus OmO, whose prior cloud trials did not complete. See [Codex noninteractive documentation](https://developers.openai.com/codex/noninteractive/) for CLI event semantics.

Next: extend capability-based selection to Claude Code and OpenCode without adding another orchestration model. Compare the same public task under equivalent scope and verification only when both providers are available and authorized; no cost or performance superiority claim yet.
