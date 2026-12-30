"""Common adapter boundary: controller-owned working copy, deadline, and private metrics.

Exit zero means a candidate was produced, not that it is accepted. The controller
alone decides acceptance after checking scope, gates and configured review.
"""
import json
import os
from pathlib import Path


def write_metrics(metrics):
    """Write only structured adapter telemetry to the controller-owned location."""
    if path := os.environ.get("COMMITVERDICT_METRICS_FILE"):
        Path(path).write_text(json.dumps(metrics))


def token_counts(usage, fields):
    """Normalize reported counts; omitted/invalid counters remain unknown."""
    if not isinstance(usage, dict):
        return {}
    return {target: usage[source] for source, target in fields.items()
            if type(usage.get(source)) is int and 0 <= usage[source] < 2**63}
