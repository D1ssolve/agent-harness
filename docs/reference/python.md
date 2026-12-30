# Python API

[Documentation](../README.md) · [External verification](../project/VERIFICATION.md) · [Receipt fields](receipts.md)

Install the `commitverdict` distribution from a trusted checkout. The `commitverdict.external` module accepts a frozen `Change` descriptor and local paths. It runs without a model, agent configuration or MCP service. The commands in your profile still determine what gets executed.

## Verify and audit a commit

The following example uses the [CI runner environment](../integrations/ci.md) and an isolated profile. Run it from a trusted directory. Keep the output directory and caller-supplied identity separate from the candidate.

```python
import os
from pathlib import Path
from tempfile import mkdtemp
from commitverdict.external import Change, audit, verify

profile = Path(os.environ["OPERATOR_PROFILE"])
change = Change(base=os.environ["BASE_SHA"], candidate=os.environ["HEAD_SHA"])
private = Path(mkdtemp(dir=os.environ["PRIVATE_DIR"]))
output = private / "result"
result = verify(change, profile=profile, repo=Path(os.environ["CHECKOUT"]), output=output)
if result["decision"] != "accepted":
    raise SystemExit(result["reason"])
evidence = audit(change, profile=profile, receipt=output / "receipt.json")
if evidence["decision"] != "consistent":
    raise SystemExit(evidence["reason"])
print(evidence["accepted_sha"])
```

For a patch, provide `Change(base=base_sha, patch=Path("update.patch"))`. Choose exactly one of `candidate` and `patch`. The audit reads the patch again and compares the bytes with the recorded digest. The accepted Git object belongs to the private clone.

## Error handling

A rejected candidate returns a decision. Invalid arguments, policy errors or unreadable inputs can raise exceptions such as `ValueError` or `OSError` before a receipt exists. Treat them as a stop. Never publish a result just because a file is present.

`verify` and `calibrate` default to `trust_host=False`. Set it to `True` only for fully trusted local fixtures when intentionally running without isolation. For calibration, supply `repo`, `output`, `profile`, `base`, `bad`, `good` and `expect_failure` as keyword arguments. Check `passed`. See [evaluation](../guides/evaluation.md) for the two required controls.
