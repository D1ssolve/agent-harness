"""Read-only execution preflight; does not dispatch a model, Docker or a host command."""

OPERATIONS = ("inspect", "edit", "verify")
CONTAINER_PENDING = "docker_runner_not_ready"


def preview(operation, *, use_selected_worktree=False, selected=None):
    if not isinstance(operation, str) or operation not in OPERATIONS:
        raise ValueError("invalid_execution_operation")
    if type(use_selected_worktree) is not bool:
        raise ValueError("invalid_worktree_request")
    common = {"version": 1, "operation": operation, "preview_only": True, "host_fallback": False}
    if use_selected_worktree and selected is None:
        return {**common, "mode": None, "status": "blocked", "reason": "authorized_worktree_required",
                "message": "Запрошенный worktree не выбран или не разрешён. Ничего не запущено."}
    if operation == "inspect":
        return {**common, "mode": "native_read_only", "status": "planned",
                "reason": "inspection_does_not_need_write_or_execution",
                "message": "Только чтение кода на хосте: без правок, сборки и запуска кода проекта."}
    if use_selected_worktree:
        return {**common, "mode": "docker_worktree", "status": "blocked", "reason": CONTAINER_PENDING,
                "branch": selected["branch"],
                "message": "Docker на выбранном worktree. Контейнерный запуск ещё не подключён."}
    return {**common, "mode": "docker_disposable", "status": "blocked", "reason": CONTAINER_PENDING,
            "message": "Docker в отдельной копии проекта. Контейнерный запуск ещё не подключён."}
