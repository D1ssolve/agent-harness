# Package preview and release checklist

[README](../../README.md) · [Validation scope](PROGRESS.md) · [Contributing](../../CONTRIBUTING.md)

The repository currently provides a source-installable preview. The PyPI name in `pyproject.toml` is the selected distribution name, not a publication or a reserved name. Do not claim an index release exists until it does.

## Build and check without publishing

From a trusted checkout with Python 3.11+ and Git:

```sh
python3 -m venv .release-venv
. .release-venv/bin/activate
python -m pip install build twine
python -m build
python -m twine check --strict dist/*
```

Use a clean environment to install the wheel, not an editable checkout, and run the verification entry point from outside the source directory. For example:

```sh
wheel=$(realpath dist/*.whl)
smoke=$(mktemp -d)
python3 -m venv "$smoke/venv"
"$smoke/venv/bin/python" -m pip install --no-index --no-deps "$wheel"
(cd "$smoke" && "$smoke/venv/bin/commitverdict" --version && "$smoke/venv/bin/commitverdict" demo --summary)
```

`realpath` is available on supported Linux and modern macOS. Build from a clean checkout, without private files or stale artifacts. The [Package preview workflow](../../.github/workflows/package.yml) builds the wheel and sdist, checks their metadata, hashes them, installs the produced wheel outside the source tree, and runs the offline demo on Linux and macOS. It does not hold publishing credentials or upload a release to PyPI. The verified main snapshot and exact successful workflow runs are recorded in [release validation](PROGRESS.md).

## Migration from the unpublished Axios 1.0.0 preview

The command, import namespace and package name are now `commitverdict`. The operator environment prefix is `COMMITVERDICT_` (including CI and Hermes), and the optional shell loader is `commitverdict-hermes.zsh`. The canonical repository is now [D1ssolve/commitverdict](https://github.com/D1ssolve/commitverdict). Repository renaming and package publication are separate operations.

Do not run an in-place migration of existing profiles or approvals. Review old command paths and environment values; keep private control state intact. Reconfigure installations from the new trusted checkout, re-run preflight, re-review any approvals, and generate new receipts. The 1.1.0 candidate changes the engine version again: neither a 1.0.0 nor a 1.0.1 receipt satisfies its audit. Do not copy old approval digests or substitute a changed engine version in old evidence.

## Before publication

- Confirm the public name, CLI and package name. A missing package-index page alone does not prove the name is available. Check the final repository URL and metadata.
- Review all changes and release notes. Confirm the approved commit and successful protected-branch CI. Confirm the package-preview workflow succeeded for that commit. Inspect the exact wheel and sdist files plus their SHA256 manifests.
- Preserve the evidence boundary: describe the demo as a synthetic fixture; describe live agent or cross-tool results only after actual controlled measurement. Document what was skipped and which integrations were not validated.
- Create a draft GitHub release for the agreed version. A publication decision is separate from producing the package.

After name approval and account setup, prefer [PyPI Trusted Publishing](https://docs.pypi.org/trusted-publishers/) to a stored long-lived upload token. Configure the publisher against the final repository, a dedicated workflow and protected publishing environment. Re-review the publishing workflow when those details are known. No existing workflow publishes automatically.

Only after explicit publication approval, publish the exact checked artifacts and verify the public project page/version. Test installation of the final distribution in a fresh environment. Do not overwrite an existing version or mark launch complete before the public installation succeeds.
