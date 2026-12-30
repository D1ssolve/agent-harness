"""Isolation policy admission. Docker is the only confinement backend."""

MODES = ("none", "docker")


def check_mode(mode, runtimes):
    # Old profiles must be migrated by the operator, never silently downgraded.
    if mode == "bwrap":
        raise ValueError("bubblewrap_removed_migrate_to_docker")
    if mode not in MODES:
        raise ValueError("invalid isolation mode")
    if not isinstance(runtimes, tuple) or runtimes:
        raise ValueError("runtime_mounts_removed_use_pinned_docker_image")
