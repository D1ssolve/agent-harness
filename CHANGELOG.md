# CommitVerdict releases

## 1.0.1 · Public release candidate (not yet published)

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
