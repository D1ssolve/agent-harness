# Codex CLI, Claude Code and OpenCode

[Documentation](../README.md) · [Registered jobs](../guides/jobs.md) · [Hermes and OmO](hermes.md)

Choose an executor when Axiom should dispatch the task itself. To validate another tool’s completed commit, skip all provider setup and use [verify](../project/VERIFICATION.md).

## Configure a direct job

The operator creates `CONTROL/jobs/logic.json` on private storage. Replace all example values and review the exact task and approved context with the provider owner before enabling a cloud route. The following template illustrates a registered v2 job. It does not supply a provider account, executable, test suite or credentials.

```json
{
  "repo": "/work/approved-project",
  "executor": {
    "kind": "codex-cli",
    "binary": "/opt/tools/codex",
    "home": "/private/profiles/logic",
    "model": "APPROVED_MODEL",
    "task": "Preserve the last partial page in src/logic.py",
    "allow_cloud_context": true
  },
  "allowed_paths": ["src/logic.py"],
  "gates": [{"name": "pagination", "argv": ["/opt/tests/pages"]}],
  "reviewer": {"name": "review", "argv": ["/opt/tests/review"]},
  "max_attempts": 1,
  "step_seconds": 120,
  "total_seconds": 300,
  "verification": {
    "spec": {
      "goal": "Preserve the last partial page in src/logic.py",
      "criteria": ["Five items require two pages when a page holds four"]
    },
    "invariants": [{"id": "PAGE", "criterion": 1, "check": "pagination"}]
  }
}
```

The binary must be an absolute executable path. Use an owner-only dedicated directory for `home`, outside the repository, with no symlink. Keep keys out of the job and command line. Match `executor.task` to the goal exactly. Run `axiom run logic --control CONTROL --request-id ticket-123` after provisioning.

Direct adapters require one noninteractive attempt. They cannot be combined with raw `routes`, OmO workflow settings, a bound worktree or controller isolation other than `none`. Native tool permissions do not confine all host reads. Use only approved inputs on a suitably restricted host. For Critical admission, verify the resulting SHA separately under an isolated [external policy](ci.md).

## Adapter differences

| Kind | Axiom requests | Evidence and limitations |
| --- | --- | --- |
| `codex-cli` | Ephemeral JSONL execution, dedicated `CODEX_HOME` and workspace-write mode | [Public wtui trial](../evaluations/codex-wtui-live.json) accepted one candidate. |
| `claude-cli` | Bare print mode, an explicit model, no persisted session and limited tools | Requires a private `api-key` file in the dedicated home. Covered by CLI fixtures. |
| `opencode-cli` | Standalone V2 run with a generated configuration, dedicated data home and restricted edits | [Local oMLX trial](../evaluations/opencode-omlx-wtui-live.json) completed the turn but failed independent checks. Archived sessions remain in the data home. |

Axiom validates terminal events and the candidate diff independently. A zero exit from an adapter cannot approve its own change. Reported token counts may be partial. The requested model field does not independently attest the actual route.

## Local oMLX through OpenCode

Replace the entire `executor` object with the following and use your configured limits. Keep the task identical to the registered goal.

```json
{
  "kind": "opencode-cli",
  "binary": "/opt/tools/opencode",
  "home": "/private/profiles/local",
  "model": "omlx/LOCAL_MODEL_ID",
  "task": "Preserve the last partial page in src/logic.py",
  "allow_cloud_context": false,
  "local_endpoint": "http://127.0.0.1:17632/v1",
  "context_tokens": 65536,
  "output_tokens": 4096
}
```

The local adapter requires literal IPv4 loopback, HTTP, an explicit port and the exact `/v1` path. The model must use the `omlx/` prefix. Use positive integer limits with `output_tokens < context_tokens <= 1048576`. Provision the dedicated `api-key` file with mode `0600` and directory mode `0700`. This configures the route. Enforce network restrictions independently.

[Profile validation](../../harness/executors/profiles.py) · [Evaluation evidence](../evaluations/README.md)
