# Registered executor adapters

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

**Scope:** only separately registered, one-attempt noninteractive tasks. No automatic registered-adapter use in existing bound worktrees, no dynamic conversational workflow or provider fallback yet. This is the native Codex workspace sandbox plus a disposable Git checkout, **not Docker/VM isolation of the agent or isolation against reading arbitrary host paths**. Existing isolated OmO modes remain unchanged. Do not use this first path for adversarial or confidential workspaces needing stronger read isolation. A dedicated authorized profile is necessary for any live Codex request. Docker execution with scoped credentials is a later separate increment.

## Verification

Mock CLI tests exercise the real controller entry point, immutable task snapshot, normalized telemetry, passing independent gates and rejection of out-of-scope changes or failed turns. Native Codex v0.179.0 passed a live registered job on the [pinned public wtui slice](../evaluations/codex-wtui-live.json): one attempt, 20.802 s executor, 4.222 s independent Docker gate, 26.125 s end-to-end, accepted, original source unchanged. CLI reported 66,825 input tokens (62,180 cached), 410 output; no cost report, actual model route not independently verified. Calibration passed (existing tests pass, independent cases reject original and accept the reference). The candidate was disposable and not pushed. This is one result, not proof of equivalent quality or token savings versus OmO, whose prior cloud trials did not complete. See [Codex noninteractive documentation](https://developers.openai.com/codex/noninteractive/) for CLI event semantics.

## Claude Code and OpenCode: registered direct profiles

Use the same job JSON above; change only `executor.kind`, the absolute executable,
dedicated private home and explicitly approved model. No controller, gate or
review changes are needed. The controller accepts one attempt and performs the
same literal candidate scope check; an executor cannot choose verification
commands. Native process handling and metrics validation are shared by all three.

| Kind | Native launch | Profile / model | Verified |
| --- | --- | --- | --- |
| `codex-cli` | Codex exec, ephemeral JSONL | Dedicated CODEX_HOME; explicit model | Controller fixtures + live public task |
| `claude-cli` | Claude Code bare print, stream-json | Dedicated 0700 home with operator-provisioned `api-key` file (0600); explicit Claude model | Controller fixtures only; CLI absent on development Mac |
| `opencode-cli` | OpenCode **V2** standalone run, archived JSONL | Dedicated data home (XDG_DATA_HOME), e.g. provider/model; generated temporary config | Controller fixtures + [live local oMLX trial](../evaluations/opencode-omlx-wtui-live.json); CLI succeeded, independent gate rejected patch |

Claude uses documented [bare mode](https://code.claude.com/docs/en/headless), no session
persistence, an explicit empty MCP list, Read/Edit/Write/Glob/Grep only and
dontAsk permissions. Bare mode does not reuse claude.ai subscription login.
The key is read only from the private operator-provisioned file and supplied to
the child environment; absent, symlinked, group/world-accessible or malformed
keys fail before dispatch. Never paste a key into the job or command line.
No automatic fallback to ordinary print mode or a new billing account.
The CLI must support those flags. A future subscription-based native path needs
its own verification. The root project Claude configuration is refused.

OpenCode uses the documented [standalone CLI](https://opencode.ai/docs/cli/)
without the shared server or --auto. Its generated per-run config selects an
explicit bounded primary agent, denies all permissions except read/glob/grep
and literal configured edit paths, refuses project OpenCode config at the
checkout root and sets OPENCODE_DISABLE_PROJECT_CONFIG. A separate
XDG_DATA_HOME is required for operator-approved authentication; the normal
OpenCode/OmO data and global configuration are not copied. Authentication can be
provisioned with the official auth login flow using the same private data
directory and a separate config/HOME. Archived sessions still exist in the
dedicated data profile; archive is not deletion. Never put credentials in a
repository or receipt.

### Local oMLX model with OpenCode

Use the same registered job and independent checks but replace the executor
object with the following. The operator sets the actual model ID and the
server's configured context and output limits.

```json
{
  "kind": "opencode-cli",
  "binary": "/absolute/path/to/opencode",
  "home": "/absolute/path/to/private-local-profile",
  "model": "omlx/gemma-4-E4B-it-oQ4e-mtp",
  "task": "Implement the explicitly approved task",
  "allow_cloud_context": false,
  "local_endpoint": "http://127.0.0.1:17632/v1",
  "context_tokens": 65536,
  "output_tokens": 4096
}
```

The endpoint must be HTTP on the literal IPv4 loopback address, with an explicit
valid port and the exact /v1 path. Only the configured `omlx` provider is
allowed; the same model is also selected for title generation. The temporary
OpenCode configuration disables update checks. The local server's key is
provisioned in a dedicated 0600 `api-key` file inside the 0700 profile, outside
version control; only the child environment receives it. No fallback to cloud
providers is configured. Actual OpenCode V2.6.6 configuration validated the provider policy. On the
public wtui task, local Gemma completed the adapter turn in 49.262 s, but
the independent Docker behavior gate rejected its candidate. Total 58.209 s,
one attempt; original unchanged. This proves the execution path, not coding
quality. This is not an OS-level egress restriction. See [OpenCode's
custom provider configuration](https://opencode.ai/docs/models/).

These are **native tool-policy controls, not OS sandboxing** for Claude or
OpenCode. Managed/system configuration, native implementation and provider
behavior are not proven isolated. Use only approved, non-adversarial public
context until stronger read isolation is available. Independent behavior and
review gates remain controller-owned. No claim that these agents themselves
run inside Docker.

Claude success requires exactly one result with subtype success and is_error
false, plus exit zero; its uncached/cache counters are normalized to inclusive
input only when all are reported. OpenCode success requires a final stop
step_finish and zero exit, with no error, invalid or duplicate terminal event.
Per-step reported counters are summed only if all steps report the field; no
inferred billing or actual route. Both reject timeouts, malformed streams,
missing completion, failed candidate scope and failed gates. No live cloud
calls were made for these two adapters. Compare providers only after each is
authorized and validated on the same public task; no cost or performance
superiority claim yet.
