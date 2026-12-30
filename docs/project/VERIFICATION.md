# Verify a commit and a patch

[Documentation](../README.md) / [CLI](../reference/cli.md) / [Receipt fields](../reference/receipts.md)

This walkthrough checks a real Git change without a model. It creates a temporary repository with one file, `offset.txt`. The program computes `(items + offset) // 4`. The requirement is the smallest number of pages that fit every item.

For five items, offset `0` gives one page and loses an item. Offset `3` gives two. The [check](../../examples/verification/pages.py) also tests empty input, exact boundaries and other counts. The [profile](../../examples/verification/pages.json) binds criterion 1 to invariant `PAGES-1` and check `minimal`. A separate review tries all other decimal offsets.

## Run the complete example

Use Python 3.11+ and Git from a trusted CommitVerdict checkout on Linux or macOS. Run this block in a new shell at the repository root. The block creates its own data and uses `--trust-host` to run trusted local checks. Do not reuse host execution for a pull request from an untrusted source.

```sh
set -eu
umask 077
work=$(mktemp -d "${TMPDIR:-/tmp}/commitverdict.XXXXXXXX")
repo="$work/source"
git init -q "$repo"
git -C "$repo" config core.hooksPath /dev/null
git -C "$repo" config commit.gpgsign false
git -C "$repo" config user.name Fixture
git -C "$repo" config user.email fixture@localhost
echo 0 > "$repo/offset.txt"
git -C "$repo" add offset.txt
git -C "$repo" commit -qm base
base=$(git -C "$repo" rev-parse HEAD)
echo 3 > "$repo/offset.txt"
git -C "$repo" commit -qam candidate
sha=$(git -C "$repo" rev-parse HEAD)
python3 - "$work/profile.json" <<'PY'
import json, pathlib, sys
d = pathlib.Path('examples/verification').resolve()
profile = json.loads((d / 'pages.json').read_text())
for check in [*profile['gates'], profile['reviewer']]:
    check['argv'][:3] = [sys.executable, '-I', str(d / 'pages.py')]
pathlib.Path(sys.argv[1]).write_text(json.dumps(profile))
PY
python3 -m commitverdict preflight --profile "$work/profile.json"
python3 -m commitverdict verify --profile "$work/profile.json" --trust-host \
  --repo "$repo" --base "$base" --candidate "$sha" --output "$work/first"
git -C "$repo" diff --binary "$base" "$sha" > "$work/update.patch"
python3 -m commitverdict verify --profile "$work/profile.json" --trust-host \
  --repo "$repo" --base "$base" --patch "$work/update.patch" --output "$work/second"
python3 -m commitverdict audit --profile "$work/profile.json" --base "$base" --candidate "$sha" \
  --receipt "$work/first/receipt.json"
python3 -m commitverdict audit --profile "$work/profile.json" --base "$base" --patch "$work/update.patch" \
  --receipt "$work/second/receipt.json"
echo 1 > "$repo/offset.txt"
git -C "$repo" commit -qam negative
bad=$(git -C "$repo" rev-parse HEAD)
python3 -m commitverdict calibrate --profile "$work/profile.json" --trust-host --repo "$repo" \
  --base "$base" --bad "$bad" --good "$sha" --expect-failure minimal --output "$work/calibration"
printf 'Private example directory: %s\n' "$work"
```

## Read the result

| Operation | What to look for |
| --- | --- |
| `preflight` | `risk` is `advanced` and `issues` is empty. This checks the profile structure and required reviews. |
| First `verify` | `first/receipt.json` contains `decision: accepted` and `accepted_sha` equals the requested commit. |
| Second `verify` | `second/receipt.json` binds `patch_sha256` to the supplied bytes. CommitVerdict creates a commit inside its private clone. |
| Both `audit` calls | `decision: consistent`. The stored evidence agrees with the supplied identity and policy. |
| `calibrate` | `passed: true`, `negative: exit_1` and `positive: pass`. The known defect must fail at `minimal`. |

The final commit in the temporary **source** is deliberately faulty. The accepted versions are available in `first/run/accepted-1` and `second/run/accepted-1` under the printed directory. Keep that directory while inspecting the results. A patch commit can exist only in its private clone.

## Adapt it to your repository

1. Create your own [operator profile](../reference/policy.md) outside the checked repository. Replace the example paths, commands and pagination rule. Keep your tests under separate control.
2. Select a full lowercase base commit ID and a descendant candidate available locally, or provide a nonempty patch up to 8 MiB. Use a new private output directory outside the source for every check.
3. Configure [isolation and CI](../integrations/ci.md). For deployment, verify the final SHA again if rebasing, squashing or applying the patch changed the commit ID.
4. If a run is blocked, inspect [the first failure](../reference/receipts.md). Only a trusted accepted external v2 receipt can pass `audit`. A matching receipt alone cannot establish who created it.

For model-assisted changes, start with [registered jobs](../guides/jobs.md).
