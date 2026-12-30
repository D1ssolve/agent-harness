"""Build the same controller policy for external changes and registered jobs."""
from commitverdict import verification
from commitverdict.controller import loop


def policy(data, *, external=None):
    def command(item, typ):
        return typ(item["name"], tuple(item["argv"]))
    conditional = data.get("conditional_gates", [])
    if (not isinstance(conditional, list) or any(not isinstance(rule, dict)
            or set(rule) != {"name", "argv", "paths"}
            or not isinstance(rule["name"], str)
            or not isinstance(rule["argv"], list) or not all(isinstance(arg, str) for arg in rule["argv"])
            or not isinstance(rule["paths"], list) or not all(isinstance(path, str) for path in rule["paths"])
            for rule in conditional)):
        raise ValueError("invalid conditional gate configuration")
    isolation, runtimes = data.get("isolation", "none"), data.get("runtimes", [])
    if (not isinstance(isolation, str) or not isinstance(runtimes, list)
            or not all(isinstance(path, str) for path in runtimes)):
        raise ValueError("invalid isolation configuration")
    return loop.Policy(
        verification=verification.load_registry(data.get("verification"), data["allowed_paths"], data.get("repo")),
        external=external,
        routes=tuple(command(x, loop.Route) for x in data["routes"]),
        gates=tuple(command(x, loop.Gate) for x in data["gates"]),
        reviewer=command(data["reviewer"], loop.Gate),
        allowed_paths=tuple(data["allowed_paths"]), max_attempts=data["max_attempts"],
        step_seconds=data["step_seconds"], total_seconds=data["total_seconds"],
        max_cost_usd=data.get("max_cost_usd"),
        conditional_gates=tuple(loop.ConditionalGate(command(rule, loop.Gate), tuple(rule["paths"]))
                                for rule in conditional),
        isolation=isolation, runtimes=tuple(runtimes),
        native_proposal_only=data.get("native_proposal_only", False),
        max_tokens_by_role=data.get("max_tokens_by_role", {}),
        shared_hermes_budget=data.get("shared_hermes_budget"), docker_verifier=data.get("docker_verifier"))
