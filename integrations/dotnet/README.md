# CommitVerdict · .NET checks

[Documentation](../../docs/README.md) · [CI](../../docs/integrations/ci.md) · [Operator profile](../../docs/reference/policy.md)

Install [gate.py](gate.py) and your two runner executables in a trusted verification environment.
CommitVerdict launches commands from the candidate worktree. The adapter calls the runner
with two arguments, the source directory and a fresh absolute report path.
The runner runs in an empty temporary directory. Provision the SDK, package cache,
test assembly and tools ahead of time. Keep expectations and runner code outside
the candidate. In a read-only sandbox, copy permitted sources to scratch for builds.

```json
[
  {"name":"properties","argv":["/usr/bin/python3","-I","/opt/commitverdict/gate.py","fscheck","/opt/tests/property-runner","--prefix","Payments.Properties."]},
  {"name":"mutation","argv":["/usr/bin/python3","-I","/opt/commitverdict/gate.py","stryker","/opt/tests/mutation-runner","--minimum","90"]}
]
```

The array above is the value of the external profile’s `gates` field. For Critical risk set `verification.acceptance_check` to `properties` and `verification.mutation_check` to `mutation`. A separate reviewer, suite ID, isolation and operator approval are still required.

The properties runner runs the operator's FsCheck tests and writes TRX.
Select a dedicated test project. The adapter requires a matching class/method prefix
in test definitions, results for each matching ID and only passing outcomes.
The mutation runner runs Stryker.NET and writes JSON with files, mutants and status.
Only Killed, Survived and NoCoverage enter the denominator. Other outcomes or an
empty report are inconclusive. Only Killed counts toward the percentage.

The runner must return 0 for success, 1 for a completed negative test and another
code for infrastructure failure. The adapter returns 3 for missing or inconclusive
evidence and 2 for execution or parse errors. All nonzero statuses block acceptance.
The bundled tests use report fixtures. The SDK, .NET test suites, version-specific
runner scripts and package restores remain the operator's responsibility.
