"""A registered project as a session sees it: the registry entry validated into a Project, its podman tiers,
and clone mode's per-session clone of its root. session re-exports it."""
import os
import shutil
import subprocess
from dataclasses import dataclass, field

from . import cgroup, mounts, paths, presets, projectkeys, registry, scan, toulmin
from .config import HOME
from .errors import AgentboxError


@dataclass
class Project:
    """A registered project after validation: real grant paths, effective settings (`eff`) and stored keys."""
    name: str
    root: str
    data_ro: list
    data_rw: list
    mask_skip: list
    extra_domains: list
    swap: dict
    eff: dict                      # setting -> (value, source)
    mask: list = field(default_factory=list)   # the project's own masks (names and root-relative paths)
    toulmin: bool = False         # the Toulmin integration (toulmin.py): tm start/confirm/serve/end around the session
    mount: str = ""               # "checkout" | "clone" | "" (decide from toulmin and the root; see Session.mount_mode)
    build_memory: int = 2 << 30    # bytes; the gate's per-build limit
    history_secrets_accepted: list = field(default_factory=list)
    # the accepted findings' signatures, or (from before those were recorded) their fingerprint string
    grant_exposure_accepted: object = ""
    compose_project: str = ""      # the live stack's compose project (default: the project name)
    observe_logs: bool = False     # observe tier may read the live stack's logs (off: they can hold secrets)
    preset: str = ""
    dev_images: list = field(default_factory=list)   # extra image name patterns the dev tier may run/build from
    compose_project_explicit: bool = False
    profile: str = "on"           # "off": this project's sessions load no host profile and no plugins
    base_branch: str = ""         # the branch the work lands on; the scan names its new commits
    reviews: str = ""             # the builder this project reviews (review.py): its root is a clone of the builder's
    lan_addr: str = ""            # `ab deploy`: the LAN address the live stack publishes on
    deploy_ports: list = field(default_factory=list)      # host ports it may publish
    deploy_binds: list = field(default_factory=list)      # host directories it may bind (checked by `ab deploy`)
    deploy_files: list = field(default_factory=list)      # untracked files copied into the deploy copy
    deploy_compose: str = ""      # the compose file, root-relative ("": the first of mounts.COMPOSE_FILES)
    deploy_external: list = field(default_factory=list)   # external volumes/networks it may use
    deploy_adopted: list = field(default_factory=list)    # hand-run stack volumes adopted by name
    data_env: str = "off"         # "on": the root's env files are the real ones in sessions (check_trust)
    data_bind: str = "off"        # "on": <root>/data is live data, visible, writable, not backed up

    def value(self, key):
        """The effective value of setting `key` (without its source)."""
        return self.eff[key][0]


def _no_commas(path, what):
    """Raise AgentboxError for a path with a comma or newline (they would break a `--mount=` argument)."""
    if "," in path or "\n" in path:
        raise AgentboxError(f"{what} {path!r}: paths with commas or newlines cannot be mounted safely")


def mount_mode_of(root, mount, toulmin):
    """The rule behind Session.mount_mode, for callers that hold a registry entry rather than a session
    (review.sync): the stored `mount` wins; otherwise clone when Toulmin is on and the root is a git repository."""
    if mount:
        return mount
    return "clone" if toulmin and os.path.isdir(os.path.join(root, ".git")) else "checkout"


def _git_env():
    """The repo's own config as the only one for the launcher's git calls on agent-written trees: no system
    or global config (a `core.hooksPath` or `diff.external` there would run on the host), no prompts."""
    return dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")


def clone_root(settings, project_name, session, root):
    """Clone mode: `git clone --no-hardlinks <root> projects/<name>/clones/<session>/`, then a session branch.
    Returns {"clone", "branch", "base"}; base is the commit the clone was made from. The clone is kept after
    the session (`ab project clean` removes it). Nothing here touches the owner's repository: a clone reads
    it, and no push, merge or branch deletion is ever made there."""
    if not os.path.isdir(os.path.join(root, ".git")):
        raise AgentboxError(f"project {project_name}: mount = clone needs a git repository at {root} (no .git); "
                            "use mount = checkout, or `git init` it")
    base_dir = settings.clones_dir(project_name)
    os.makedirs(base_dir, mode=0o700, exist_ok=True)
    clone = os.path.join(base_dir, session)
    if os.path.lexists(clone):
        raise AgentboxError(f"{clone} already exists; `ab project clean {project_name}` removes old clones")
    branch = f"agentbox/{session}"
    # scan.GIT_SAFE: the clone is made from an agent-written tree, so nothing its config names may run here
    p = subprocess.run(["git", *scan.GIT_SAFE, "clone", "-q", "--no-hardlinks", root, clone], capture_output=True,
                       text=True, env=_git_env())
    if p.returncode != 0:
        raise AgentboxError(f"clone mode: `git clone` failed: {p.stderr.strip()[-400:]}")
    base = toulmin.head_of(clone)
    if not base:
        shutil.rmtree(clone, ignore_errors=True)
        raise AgentboxError(f"project {project_name}: {root} has no commits yet, so there is nothing to clone a "
                            "session branch from; commit first, or use mount = checkout")
    p = subprocess.run(["git", "-C", clone, *scan.GIT_SAFE, "checkout", "-q", "-b", branch], capture_output=True,
                       text=True, env=_git_env())
    if p.returncode != 0:
        shutil.rmtree(clone, ignore_errors=True)
        raise AgentboxError(f"clone mode: could not create branch {branch} in the clone: {p.stderr.strip()[-300:]}")
    return {"clone": clone, "branch": branch, "base": base}


def protected_extra(settings):
    """Launcher-owned paths no grant may include (the token and key directories can sit outside the config
    dir, so they are listed on their own)."""
    from .keys import keys_dir
    return [settings.config_dir, settings.data_dir, settings.run_dir, keys_dir(settings),
            os.path.dirname(settings.token_file("claude"))]


def _check_read_only_root(name, root, data_rw, eff):
    """`code = ro` (docs/readonly-root-proposal.md): refuse a writable grant inside the root (D1) and the dev
    podman tier (D2). Raises AgentboxError."""
    inner = [d for d in data_rw if d == root or d.startswith(root.rstrip("/") + "/")]
    if inner:
        raise AgentboxError(f"project {name}: the project root is read-only (code = ro), so a writable data_rw "
                            f"grant inside it ({', '.join(inner)}) is not allowed: put the writable directory "
                            "outside the root")
    if (eff["podman"][0] or {}).get("tier") == "dev":
        raise AgentboxError(f"project {name}: the dev podman tier is not built with a read-only project root "
                            "(code = ro); use `--podman none` (or observe), or `--code rw`")


def check_grant_set(name, root, data_ro, data_rw, eff):
    """The rules over a project's resolved grants as a whole that a session load and a save both apply: no
    comma or newline in a grant (a `--mount=` argument), and the read-only-root rules. Raises AgentboxError."""
    for g in [root] + list(data_ro) + list(data_rw):
        _no_commas(g, "grant")
    if eff["code"][0] == "ro":
        _check_read_only_root(name, root, data_rw, eff)


def load_project(settings, name):
    """The registered project `name`, with its grants resolved and checked: every rule `ab project add` and
    `set` apply to the stored entry before saving (grantcheck, the review and deploy-bind checks excepted:
    those read the disk or the registry and run where an entry is saved, or at session start). Raises
    AgentboxError for an unknown name or anything invalid."""
    reg = registry.load(settings.registry_path)
    if name not in reg:
        raise AgentboxError(f"no project named {name!r}; add it with `ab project add`")
    p = projectkeys.validate_entry(name, reg[name], settings=settings)
    eff = presets.effective(name, p, presets.load_presets(settings.presets_dir))
    kw = dict(home=HOME, extra_protected=protected_extra(settings))
    root = paths.check_grant(p.get("root", ""), kind=f"project {name} root", **kw)
    data_ro = [paths.check_grant(d, kind="data_ro", **kw) for d in p.get("data_ro", [])]
    data_rw = [paths.check_grant(d, kind="data_rw", **kw) for d in p.get("data_rw", [])]
    check_grant_set(name, root, data_ro, data_rw, eff)
    # A hand-written overlap is caught here too, not only where it was registered.
    paths.check_overlaps(name, {"root": root, "data_ro": data_ro, "data_rw": data_rw}, reg)
    data_env = _check(name, "data_env", p.get("data_env", "off"))
    data_bind = _check(name, "data_bind", p.get("data_bind", "off"))
    check_trust(name, root, eff, data_env=data_env, data_bind=data_bind, mount=p.get("mount", ""),
                toulmin=bool(p.get("toulmin")), mask=p.get("mask", []))
    return Project(name=name, root=root, data_ro=data_ro, data_rw=data_rw,
                   mask_skip=list(p.get("mask_skip", [])), extra_domains=list(p.get("extra_domains", [])),
                   mask=_check(name, "mask", p.get("mask", [])),
                   toulmin=_check(name, "toulmin", p.get("toulmin", False)),
                   mount=_check(name, "mount", p["mount"]) if p.get("mount") else "",
                   swap=mounts.effective_swap(_check(name, "swap", p.get("swap", {}))), eff=eff,
                   build_memory=cgroup.parse_size(
                       _check(name, "build_memory", p.get("build_memory", settings.build_memory),
                              settings=settings)),
                   history_secrets_accepted=list(p.get("history_secrets_accepted", [])),
                   grant_exposure_accepted=p.get("grant_exposure_accepted") or "",
                   compose_project=_check(name, "compose_project", p.get("compose_project", name)),
                   observe_logs=_check(name, "observe_logs", p.get("observe_logs", False)),
                   preset=str(p.get("preset") or ""),
                   dev_images=_check(name, "dev_images", p.get("dev_images", [])),
                   profile=_check(name, "profile", p.get("profile", "on")),
                   base_branch=_check(name, "base_branch", p["base_branch"]) if p.get("base_branch") else "",
                   reviews=_check(name, "reviews", p["reviews"]) if p.get("reviews") else "",
                   lan_addr=p.get("lan_addr", ""), deploy_ports=list(p.get("deploy_ports", [])),
                   deploy_binds=list(p.get("deploy_binds", [])), deploy_files=list(p.get("deploy_files", [])),
                   deploy_compose=str(p.get("deploy_compose") or ""),
                   deploy_external=list(p.get("deploy_external", [])),
                   deploy_adopted=list(p.get("deploy_adopted", [])),
                   data_env=data_env, data_bind=data_bind,
                   # Explicit only when it names a DIFFERENT stack: storing the default must not waive the
                   # ownership check.
                   compose_project_explicit=bool(p.get("compose_project")
                                                 and p["compose_project"] != name))


TRUST_KEYS = ("data_env", "data_bind")
# The one text each setting's warning is built from: the session-start WARNING line, the scan record, `ab project
# show` and the --help of both flags say the same thing.
TRUST_WARNING = ("only for an agent you trust: the agent can read, print and send these secrets and this data; "
                 "the masks are the safety net you are turning off")


def trust_warnings(name, root, data_env, data_bind):
    """The WARNING lines a session start prints (and records) for the trusted opt-outs that are on."""
    out = []
    if data_env == "on":
        out.append(f"data_env is on for {name}: this session sees the REAL env files (.env, .env.*, *.env) in "
                   f"{root} instead of the dev swap; {TRUST_WARNING}")
    if data_bind == "on":
        out.append(f"data_bind is on for {name}: the live data in {mounts.data_dir(root)} is visible and WRITABLE "
                   f"to the agent and is not in the pre-session snapshot (it is yours to back up); {TRUST_WARNING}")
    return out


def check_trust(name, root, eff, *, data_env="off", data_bind="off", mount="", toulmin=False, mask=()):
    """Refuse a trusted opt-out where it cannot mean what it says: either one (`data_env`, `data_bind`) in
    clone mode; `data_bind` also with a read-only root (`code = ro`), a read-only-data preset (`data =
    ro-only`) or a mask over `./data`. Raises AgentboxError. (A ceiling preset is refused
    earlier, by presets.effective.) Run where the entry is saved (add/set/init) and where a session loads it.
    See docs/decisions.md, "19 Nov 2026: the trusted opt-outs, `data_env` and `data_bind` (Tim)"."""
    on = [k for k, v in (("data_env", data_env), ("data_bind", data_bind)) if v == "on"]
    if not on:
        return
    code = eff["code"][0]
    if data_bind == "on" and code == "ro":
        raise AgentboxError(f"project {name}: data_bind = on makes {mounts.data_dir(root)} writable live data, and "
                            "the project root is read-only (code = ro); use `--code rw`, or put the data in a "
                            "--data-rw grant outside the root")
    if data_bind == "on" and eff["data"][0] == "ro-only":
        raise AgentboxError(f"project {name}: data_bind = on makes {mounts.data_dir(root)} writable live data, and "
                            f"this preset allows read-only data only (data = ro-only); use another preset, or a "
                            "--data-ro grant")
    if code != "ro" and mount_mode_of(root, mount, toulmin) == "clone":
        raise AgentboxError(f"project {name}: {' and '.join(on)} = on with clone mode would show the agent nothing: "
                            "a session's clone holds only what is committed, and a real .env and ./data are "
                            "untracked. Use `--mount checkout`, or turn " + " and ".join(on) + " off")
    if data_bind == "on":
        clash = [m for m in mask if m.rstrip("/") in (mounts.DATA_DIR, "./" + mounts.DATA_DIR)]
        if clash:
            raise AgentboxError(f"project {name}: data_bind = on shows {mounts.data_dir(root)} to the agent, and the "
                                f"mask {', '.join(clash)} hides it; drop one of them (a bare-name mask covers every "
                                "directory of that name: use a path such as ./other/data to mask another one)")


def _check(name, key, value, **kw):
    """One stored value, through its own validator in the settings table (projectkeys.KEYS)."""
    return projectkeys.validate_value(key, f"project {name}", value, **kw)


def podman_access(project):
    """The compose project the session may observe, or None. (The dev tier is `dev_tier`.) The exec tier on
    the live stack is refused: the gate scopes exec to the session's own dev containers only."""
    podman = project.value("podman") or {}
    tier, live = podman.get("tier", "none"), podman.get("live")
    if "exec" in (tier, live):
        raise AgentboxError(f"project {project.name}: exec on the live stack is not offered; use observe for the "
                            "live stack, and the dev tier for a stack of the agent's own")
    if "observe" in (tier, live):
        return project.compose_project
    return None


def dev_tier(project):
    """Does the project use the dev podman tier?"""
    return (project.value("podman") or {}).get("tier") == "dev"
