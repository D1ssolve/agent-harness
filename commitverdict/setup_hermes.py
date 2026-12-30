"""Workspace-local bootstrap for the official Hermes v0.23.6 release (macOS)."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from commitverdict.workspace import authorize, authorized as scope_authorized, binding, select_workspace

RUNTIME = ROOT / ".runtime"
HERMES_INTEGRATION = ROOT / "integrations/hermes"
HOME_DIR = RUNTIME / "hermes-user"
PROFILE = RUNTIME / "hermes-home"
SOURCE = RUNTIME / "hermes-agent"
EXTENSIONS = RUNTIME / "extensions.json"
COMMIT = "a6d60eda2aa6d0bf59189a79647ca8e35600a141"
UPSTREAM = "https://github.com/NousResearch/hermes-agent.git"
TAG = "v0.23.6"


def tool_path():
    base = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    omo = shutil.which("omo")
    return f"{Path(omo).parent}:{base}" if omo else base


def omo_location():
    binary = shutil.which("omo")
    return {"COMMITVERDICT_OMO_HOME": str(Path.home()),
            **({"COMMITVERDICT_OMO_BIN": str(Path(binary).absolute())} if binary else {})}


def environment():
    return {
        "PATH": tool_path(),
        "HOME": str(HOME_DIR),
        "HERMES_HOME": str(PROFILE),
        "HERMES_DISABLE_LAZY_INSTALLS": "1",
        "UV_CACHE_DIR": str(RUNTIME / "uv"),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "CI": "1",
        "LANG": "en_US.UTF-8",
        **omo_location(),
        "COMMITVERDICT_HERMES_USAGE": os.environ.get("COMMITVERDICT_HERMES_USAGE", "1"),
        **{key: os.environ[key] for key in ("COMMITVERDICT_HERMES_TOKEN_BUDGET",)
           if key in os.environ},
    }


def command(args, *, cwd=ROOT, capture=False, timeout=900):
    result = subprocess.run(args, cwd=cwd, env=environment(), check=True,
                            stdin=subprocess.DEVNULL, text=True,
                            capture_output=capture, timeout=timeout)
    return result.stdout.strip() if capture else None


def backup(config):
    name = config.with_name(f"config.{time.time_ns()}.bak")
    with config.open("rb") as old, name.open("xb") as copy:
        shutil.copyfileobj(old, copy)
    return name


def install_omo_provider():
    """Publish a versioned package, then switch the profile link atomically."""
    files = {name: (HERMES_INTEGRATION / "model-providers/omo-native" / name).read_bytes()
             for name in ("__init__.py", "plugin.yaml")}
    files.update({name: (ROOT / "commitverdict/omo" / name).read_bytes()
                  for name in ("native.py", "omo_chat.py", "chat_bridge.py", "workflows.py", "dialogue.py", "hermes_budget.py")})
    where = omo_location()
    if "COMMITVERDICT_OMO_BIN" not in where:
        raise SystemExit("OmO executable missing from PATH")
    files["omo_profile.json"] = json.dumps({"binary": where["COMMITVERDICT_OMO_BIN"],
                                           "home": where["COMMITVERDICT_OMO_HOME"]}).encode()
    versions = RUNTIME / "provider-versions"
    versions.mkdir(exist_ok=True, mode=0o700)
    digest = hashlib.sha256()
    for name, content in sorted(files.items()):
        digest.update(name.encode() + b"\0" + hashlib.sha256(content).digest())
    version = versions / digest.hexdigest()
    plugins = PROFILE / "plugins/model-providers"
    plugins.mkdir(parents=True, exist_ok=True, mode=0o700)
    link = plugins / "omo-native"
    if (link.is_symlink() and link.resolve().parent != versions) or (link.exists() and not link.is_symlink()):
        raise SystemExit(f"Existing unmanaged provider at {link}")
    if not version.exists():
        with tempfile.TemporaryDirectory(dir=versions) as tmp:
            package = Path(tmp) / "package"
            package.mkdir()
            for name, content in files.items():
                (package / name).write_bytes(content)
            package.rename(version)
    if not link.is_symlink() or link.resolve() != version:
        with tempfile.TemporaryDirectory(dir=plugins) as tmp:
            staged = Path(tmp) / "provider"
            staged.symlink_to(version, target_is_directory=True)
            os.replace(staged, link)


def install_session_commands():
    target = HERMES_INTEGRATION / "plugins/omo-sessions"
    link = PROFILE / "plugins/omo-sessions"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() and link.resolve() == target:
        return
    if link.exists() or link.is_symlink():
        raise SystemExit(f"Existing unmanaged command plugin at {link}")
    link.symlink_to(target, target_is_directory=True)


def seed_skill(skill, source, previous=frozenset()):
    """Seed procedural memory once. Hermes can refine its installed copy."""
    skill.parent.mkdir(parents=True, exist_ok=True)
    # Upgrade only the byte-identical seed from a previous release.
    stock = (skill.is_file() and not skill.is_symlink() and
             hashlib.sha256(skill.read_bytes()).hexdigest() in previous)
    if skill.exists() and not stock:
        return
    with tempfile.TemporaryDirectory(dir=skill.parent) as tmp:
        staged = Path(tmp) / "SKILL.md"
        shutil.copyfile(source, staged)
        if stock:
            os.replace(staged, skill)
        else:
            os.link(staged, skill)


def install_skills():
    seed_skill(PROFILE / "skills/software-development/omo-delegate/SKILL.md",
               HERMES_INTEGRATION / "skills/omo-delegate/SKILL.md",
               {"3ac6383570976f5d4ef39bbb1c4cc4aad714255a623d8f0ef7417d416da87818",
                "32c9349e3107ab6231af5ad31c8798d80cf4223b1b17e9f841fac907a342a2a0",
                "fbce2e294635335a2f8d8839851b653fc3d91d6e815cf0fd171d07bc38861bf2",
                "9e09a50dc9349142e5b4cbf06c834ecac927298d0d172878cbd6c3fcf6891700",
                "7a76ff7bfa6edbd86941d706c847970079076fda3597c8c188215e29cbf4f1ad",
                "8e19150df15088eb619c80ab233f4fb2696cfc11fb91dd403c4e7c36d657dd30",
                "a72f8e7e48749ab82f646e83f0ef4649254653303314a12a3d9c9a63bc1311d4"})


def extensions():
    """User extensions registered with `extension`, as (directory, manifest)."""
    try:
        dirs = json.loads(EXTENSIONS.read_text())
    except FileNotFoundError:
        return []
    return [(Path(d), json.loads((Path(d) / "extension.json").read_text())) for d in dirs]


def install_extensions(dirs):
    found = [Path(d).expanduser().resolve(strict=True) for d in dirs]
    manifests = [(d, json.loads((d / "extension.json").read_text())) for d in found]
    if (PROFILE / "config.yaml").exists():
        backup(PROFILE / "config.yaml")
    for directory, manifest in manifests:
        # ponytail: extension skills are seeded only when absent; ship a changed skill under a new name.
        for target, source in manifest.get("skills", {}).items():
            seed_skill(PROFILE / "skills" / target / "SKILL.md", directory / source / "SKILL.md")
        for name, source in manifest.get("plugins", {}).items():
            link = PROFILE / "plugins" / name
            link.parent.mkdir(parents=True, exist_ok=True)
            if link.is_symlink() and link.resolve() == directory / source:
                pass
            elif link.exists() or link.is_symlink():
                raise SystemExit(f"Existing unmanaged plugin at {link}")
            else:
                link.symlink_to(directory / source, target_is_directory=True)
            # As omo-sessions in configure(): `plugins enable` runs PM admission, which refuses the private
            # install state of this launcher; a dependency-free local plugin needs only the allow-list.
            enabled = json.loads(run_hermes(["config", "get", "--json", "plugins.enabled"]).splitlines()[-1]) or []
            if name not in enabled:
                run_hermes(["config", "set", "plugins.enabled", json.dumps([*enabled, name])])
        for name, server in manifest.get("mcp_servers", {}).items():
            missing = [key for key in server.get("env", []) if not os.environ.get(key)]
            if missing:
                raise SystemExit(f"Set {', '.join(missing)} for the {name} MCP server.")
            entry = {"command": str(Path(sys.executable).absolute()),
                     "args": ["-I", str(directory / server["script"]), str(RUNTIME / "control")],
                     "trust": "untrusted",
                     "env": {"PATH": tool_path(), "COMMITVERDICT_ROOT": str(ROOT),
                             **{key: os.environ[key] for key in server.get("env", [])}}}
            # Hermes rewrites its own YAML; a whole mapping keeps UPPER_SNAKE env names out of .env routing.
            run_hermes(["config", "set", "mcp_servers." + name, json.dumps(entry)])
    registered = [str(d) for d, _ in extensions()]
    registered += [str(d) for d in found if str(d) not in registered]
    with tempfile.NamedTemporaryFile("w", dir=RUNTIME, delete=False) as f:
        json.dump(registered, f)
    os.replace(f.name, EXTENSIONS)


def configure(*, use_omo=False):
    config = PROFILE / "config.yaml"
    existing = config.read_bytes() if config.exists() else b""
    # JSON is a subset of YAML. Refuse to reserialize independently edited YAML.
    try:
        settings = json.loads(existing) if existing else {}
    except ValueError:
        raise SystemExit(f"Preserve existing YAML in {config}. Merge the MCP entry from docs/integrations/mcp.md.")
    settings.setdefault("security", {})["allow_lazy_installs"] = False
    settings.setdefault("mcp_servers", {})["engineering"] = {
        "command": str(Path(sys.executable).absolute()),
        "args": ["-I", str(ROOT / "commitverdict/server.py"), str(RUNTIME / "control")],
        "trust": "untrusted",
        "env": {"PATH": tool_path(), **omo_location()},
    }
    if use_omo:
        install_omo_provider()
        install_skills()
        install_session_commands()
        enabled = settings.setdefault("plugins", {}).setdefault("enabled", [])
        if "omo-sessions" not in enabled:
            enabled.append("omo-sessions")
        settings["plugins"].setdefault("entries", {}).setdefault("omo-sessions", {})["mcp_allowlist"] = ["engineering"]
        settings["model"] = {"provider": "omo-native", "default": "omo-native", "api_mode": "chat_completions"}
        settings.pop("fallback_model", None)
        settings["fallback_providers"] = []
        settings.setdefault("agent", {}).setdefault("max_turns", 12)
        settings.setdefault("memory", {})["memory_enabled"] = True
        settings.setdefault("delegation", {}).update(provider="omo-native", model="omo-native", base_url="",
                                                     api_key="", fallback_providers=[])
        auxiliary = settings.setdefault("auxiliary", {})
        for slot in ("vision compression approval mcp title_generation review memory_query_rewrite "
                     "tts_audio_tags voice_chat triage_specifier kanban_decomposer profile_describer "
                     "curator group_router goal_judge monitor background_review moa_reference moa_aggregator").split():
            settings_slot = auxiliary.setdefault(slot, {})
            for key in ("base_url", "api_key", "api_mode"):
                settings_slot.pop(key, None)
            settings_slot.update(provider="omo-native", model="omo-native", fallback_chain=[])
        auxiliary["background_review"].setdefault("enabled", False)
    payload = (json.dumps(settings, indent=2) + "\n").encode()
    if payload == existing:
        return
    if config.exists():
        backup(config)
    with tempfile.NamedTemporaryFile(dir=PROFILE, delete=False) as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, config)


def checkout():
    if not SOURCE.exists():
        with tempfile.TemporaryDirectory(dir=RUNTIME) as d:
            staged = Path(d) / "tree"
            command(["git", "clone", "--depth=1", "--single-branch", "--branch", TAG,
                     "--no-checkout", UPSTREAM, str(staged)], timeout=300)
            if command(["git", "rev-parse", "HEAD"], cwd=staged, capture=True) != COMMIT:
                raise SystemExit("Release tag does not resolve to the pinned commit.")
            command(["git", "checkout", "--detach", COMMIT], cwd=staged)
            staged.rename(SOURCE)
    head = command(["git", "rev-parse", "HEAD"], cwd=SOURCE, capture=True)
    dirty = command(["git", "status", "--porcelain"], cwd=SOURCE, capture=True)
    if head != COMMIT or dirty:
        raise SystemExit("Preserving existing checkout. Expected a clean pinned Hermes tree.")


def install():
    checkout()
    backup(PROFILE / "config.yaml")
    # These upstream stages prepare the locked runtime and publish the CLI into
    # our private HOME. The prerequisites stage can modify the host and is omitted.
    for stage in ("python-deps", "products"):
        command(["/bin/bash", str(SOURCE / "scripts/install.sh"), "--stage", stage,
                 "--dir", str(SOURCE), "--hermes-home", str(PROFILE),
                 "--non-interactive", "--skip-browser", "--skip-computer-use"],
                cwd=SOURCE, timeout=3600)
    command([str(SOURCE / ".hermes/bin/hermes"), "--version"], timeout=120)


def resolve_workspace(source):
    """Ask workspace extensions first, then bind the enclosing repository."""
    import importlib.util
    for directory, manifest in extensions():
        if "workspace" in manifest:
            spec = importlib.util.spec_from_file_location("commitverdict_extension_" + manifest["name"],
                                                          directory / manifest["workspace"])
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            root = module.select(source)
            if root:
                return binding(Path(root)), manifest
    return select_workspace(source), {}


def chat_workspace(args, control):
    authorized = "--allow-omo-context" in args
    args = [a for a in args if a != "--allow-omo-context"]
    if {"--help", "-h"}.intersection(args):
        return args
    # Honor an explicit Hermes --in even when the invoking terminal is elsewhere.
    source = Path.cwd()
    for i, arg in enumerate(args):
        if arg.startswith("--in="):
            source = Path(arg[5:]).expanduser()
        elif arg == "--in" and i + 1 < len(args):
            source = Path(args[i + 1]).expanduser()
    options = [a for a in args if a.startswith("--omo-workflows=")]
    modes = []
    if options:
        from commitverdict.omo.workflows import BOUND_OPTIONAL
        raw = options[0].partition("=")[2]
        modes = raw.split(",") if raw != "none" else []
        if len(options) > 1 or set(modes) - set(BOUND_OPTIONAL):
            raise SystemExit("Укажите --omo-workflows=ulw-plan,ulw-execute,mass-ulw либо none.")
        args.remove(options[0])
    selected, extension = resolve_workspace(source)
    if options and not selected:
        raise SystemExit("--omo-workflows применяется к выбранной рабочей копии git.")
    if not selected:
        return args
    # A strict extension owns the working copy layout: no Hermes worktree and no unbound fallback.
    strict = extension.get("strict") is True
    if "--worktree" in args or "-w" in args:
        if strict:
            raise SystemExit("Рабочая копия уже выбрана расширением. Запустите hermes без --worktree.")
        return args
    root = selected["root"]
    print(f"{extension.get('label', 'Репозиторий')}: {root} ({selected['branch']})", file=sys.stderr)
    if not scope_authorized(control, selected):
        question = "Разрешить модели из профиля OmO обрабатывать код этой рабочей копии на этой ветке? [y/N] "
        if not authorized and (not sys.stdin.isatty() or input(question).strip().casefold() not in {"y", "yes", "д", "да"}):
            if strict or options:
                raise SystemExit("Чат не запущен. Для явного согласия доступен --allow-omo-context.")
            # In an ordinary repository a refusal keeps the chat with registered projects.
            print("Чат открыт без привязки к репозиторию.", file=sys.stderr)
            return args
        authorize(control, selected)
    if options:
        authorize(control, selected, "workflows.json", {"binding": selected, "modes": modes})
    # --in pins Hermes resume to this worktree as well as fresh sessions.
    os.chdir(root)
    return [*args, "--in", root]


def hermes_argv(args):
    exe = SOURCE / ".hermes/bin/hermes"
    env = environment()
    if not exe.is_file():
        installed = shutil.which("hermes")
        wrapper = ROOT / "hermes"
        if installed and Path(installed).resolve() == wrapper:
            # wtui can put the profile launcher first on PATH. Locate the
            # underlying CLI, including when another entry links to this wrapper.
            search = [entry for entry in os.get_exec_path()
                      if (Path(entry) / "hermes").resolve() != wrapper]
            installed = shutil.which("hermes", path=os.pathsep.join(search)) if search else None
        if not installed:
            raise SystemExit("Hermes CLI is missing. Run setup_hermes.py install first.")
        exe = Path(installed).resolve()
        # A source install selects its dependencies under its owning home.
        # Borrow that interpreter and keep the CommitVerdict profile and PM state private.
        owner = Path.home() / ".hermes"
        checkout_path = (owner / "hermes-agent").resolve()
        key = hashlib.sha256(os.fsencode(checkout_path)).hexdigest()[:16]
        state = owner / "installs" / key
        facts = state / "facts.json"
        if facts.is_file() and exe in {(Path.home() / ".local/bin/hermes").resolve(),
                                       (checkout_path / ".hermes/bin/hermes").resolve()}:
            venv = Path(json.loads(facts.read_text())["packages"]["venv"]["environment"]).resolve()
            if not venv.is_relative_to((state / "environments").resolve()):
                raise SystemExit("Unexpected Hermes dependency environment.")
            argv = json.loads(command([str(exe), "--print-runtime-command", "--", *args], capture=True))
            env["HERMES_INSTALL_STATE_DIR"] = str(RUNTIME / "hermes-install-state")
            return [str(venv / "bin/python"), *argv[1:]], env
    return [str(exe), *args], env


def run_hermes(args):
    argv, env = hermes_argv(args)
    return subprocess.run(argv, env=env, check=True, stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, timeout=300).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["configure", "connect-omo", "refresh-omo", "install", "extension",
                                           "version", "cli", "chat"])
    parser.add_argument("args", nargs=argparse.REMAINDER)
    options = parser.parse_args()
    os.umask(0o077)
    for path in (RUNTIME, PROFILE, HOME_DIR):
        if path.is_symlink():
            raise SystemExit(f"Workspace path is a symlink: {path}")
        path.mkdir(exist_ok=True, mode=0o700)
    if options.action in ("configure", "connect-omo", "refresh-omo", "install", "extension"):
        with (PROFILE / ".bootstrap.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if options.action == "extension":
                if not options.args:
                    raise SystemExit("Usage: setup_hermes.py extension DIR [DIR...]")
                install_extensions(options.args)
                return
            if options.action == "refresh-omo":
                install_omo_provider()
                install_skills()
                install_session_commands()
                return
            configure(use_omo=options.action == "connect-omo")
            if options.action == "install":
                install()
        return
    args = ["--version"] if options.action == "version" else options.args
    if options.action == "chat":
        args = chat_workspace(args, RUNTIME / "control")
        toolsets = ["memory", "skills", "todo", "kanban", "mcp-engineering", "clarify"]
        toolsets += [t for _, manifest in extensions() for t in manifest.get("toolsets", [])]
        args = ["chat", "--toolsets", ",".join(toolsets), *args]
    argv, env = hermes_argv(args)
    os.execve(argv[0], argv, env)


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, AttributeError) as exc:
        sys.exit(str(exc))
