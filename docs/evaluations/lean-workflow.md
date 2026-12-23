# Lean path and measured limits

![Lean process](../assets/lean-flow.svg)

Prefer the bounded `direct` engineering route without mandatory delegation; native delegation remains governed by the selected workflow and operator tool policy, not an extra blanket prohibition. The `direct` tool allowlist is unchanged; no new execution permissions are granted. `goal` and complex workflows are still available for justified work or explicit operator requests, subject to project policy. Hermes remains the coordinator, not a duplicate engineering planner. A selected worktree reaches `checked` after mandatory checks; registered isolated jobs still use their configured review and acceptance policy. No approval, scope guard, or project isolation is relaxed.

## Skills and auxiliary work

The coordinator can query SQLite FTS5, then load the particular skill with `skill_view`. The in-memory index uses the existing native catalog. It does not require a vector database or a Docker service. The OmO engineering process has `--no-skills`. Ordinary direct does not add `--no-nested-agents`; the existing restricted `native_block_mcp` baseline and no-tool coordinator/review preserve that restriction.

Newly configured profiles default to no automatic background skill/memory review, retaining memory and explicit review. Existing configured choices are preserved on bootstrap; set `auxiliary.background_review.enabled: false` in your Harness profile to opt out. Treat shared instructions as read-only during tasks and review proposed skill changes before activation; this is a workflow convention, not a filesystem sandbox.

The launcher enables local token accounting by default; set `HARNESS_HERMES_USAGE=0` to opt out. Token counts reported for the native controller are separate from Hermes' turn ledger, and missing fields are unknown, not zero.

**Optional local title generation.** On an M4/32 GB Mac this exact Gemma checkpoint served an actual Hermes title-generation call successfully through oMLX. Configure the existing Hermes auxiliary slot `title_generation` with provider `custom`, model `gemma-4-E4B-it-oQ4e-mtp`, the verified loopback OpenAI-compatible endpoint, and local credentials stored only in the private Hermes profile. Use `refresh-omo` to refresh the provider package; `connect-omo` reinitializes auxiliary routes to OmO. Native Hermes may fall back to the main model on local capacity or transport failures; an empty fallback list is not a guarantee of offline-only operation. Do not route long compression, critical classification or coding to the small model based on these trials.

## Real-code pilot (December 23, 2026)

[Public wtui revision](https://github.com/D1ssolve/wtui/commit/8878cf5f1a851885bd29020b1580a051ae0b5e8e), isolated slice of `internal/ai/text.go` and its actual tests. New acceptance criteria: replace each malformed UTF-8 byte with '?', retain encoded U+FFFD, preserve existing sanitization, rune limit and ellipsis. Seven independent cases are held outside visible model context. Old tests pass; the untouched base fails the new test; a hand-written positive control passes both. Tests run on pinned Linux ARM64 Go image in a read-only, network-disabled disposable container. This is a package slice, not a full wtui integration benchmark.

| Trial | Result | Tokens / time |
|---|---|---|
| Bounded OmO | Anthropic subscription rate limited | Unknown |
| Full controller | Executor rate limited; no reviewer dispatched | Unknown |
| Lean controller | Dry policy validation rejected invalid reviewer executable path, corrected in script; no model dispatch | Not run |
| Gemma local proposal, same source and independent acceptance | Not accepted | 866 total tokens, 11.34 s model; 15.31 s end-to-end |

The local auxiliary pilot passed 4/5 short heuristic checks and actual native title generation succeeded. Warm requests took 0.23–1.70 s; the cold title took 8.03 s including model load. The strict keyword-format case failed. The local code proposal also failed the combined scope/behavior acceptance gate, so Gemma is not promoted to engineering execution.

[Engineering report JSON](wtui-lean-benchmark.json) · [Reproducible script](wtui-lean-benchmark.py) · [Local auxiliary measurements](gemma-auxiliary-pilot.json)

Run the script without `--run-cloud` to calibrate only. For a future approved live comparison, give it the public wtui checkout, verified local Docker socket and pinned Linux Go image. Supply a fresh output path and `--run-cloud` explicitly. The script stops on provider rate limit. It compares a bounded native OmO adapter, the full controller with AI review, and the lean controller with deterministic review; all three controlled arms use the existing restricted baseline, with nested agents disabled by that baseline policy. It does not measure full Hermes orchestration, unrestricted OmO fanout, or the effect of allowing nested agents. No comparative token savings, speedup, or cost claim is justified when cloud trials do not complete. Test actual nested-agent usage and cumulative input when valid live trials are available.

The preceding skill-catalog test measured approximately 1,480 → 403 tokens in the **initial skills section only**. That is not an end-to-end cost reduction.

## Video

[Lean flow demo](../assets/agent-harness-lean-flow.mp4) — a Brag-slim presentation of the actual simplified flow and pilot boundaries. See the [storyboard](../assets/agent-harness-lean-flow-plan.md).
