"""Fixed hardening: flags every session container gets, and an audit of the final argv.

The audit runs on the complete `podman run` argv just before it executes, so no adapter,
preset or future code path can slip in a flag that weakens the sandbox.
"""
import os
import stat

from .errors import AgentboxError
from .fsutil import inside


# The gate's limits for the containers it creates, the same for a session's dev tier and a deploy: a default for
# a container that sets none, and the most one may ask for (docs/decisions.md, "2026-10-01 · Step 5 audit: A1, A4,
# B, C fixed; mounts and privilege by field table (builder)", Limits). One constant so the two gate configs cannot
# drift. Not a setting: a project's own knob is `build_memory`.
GATE_LIMITS = {"memory": 1 << 30, "pids": 1024, "memory_max": 4 << 30, "pids_max": 4096}

# /dev/shm, writable and small: with `--read-only` and `--read-only-tmpfs=false` podman's own one is read-only,
# which breaks POSIX shared memory.
# The audit accepts exactly this spec. See docs/decisions.md, "30 Nov 2026: /dev/shm is a small writable tmpfs
# (review 30 Nov, launcher #9)".
SHM_TMPFS = "--tmpfs=/dev/shm:rw,nosuid,nodev,noexec,size=64m,notmpcopyup"


def fixed_flags(settings, *, cgroup_parent):
    """The hardening flags of the containers that run agent or project code (the agent, `ab profile install`,
    the deploy runner and check): caps, read-only root, tmpfs, keep-id, limits from `settings`, plus
    `--cgroup-parent` when one is given. The sidecars (proxy, sockguard, holder) get their own in infra.py."""
    flags = [
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--read-only-tmpfs=false",
        "--tmpfs=/tmp:rw,nosuid,nodev,mode=1777,notmpcopyup",
        SHM_TMPFS,
        "--userns=keep-id",
        # podman copies the HOST's proxy variables into every container by default: a route the egress mode
        # never allowed. The session sets its own (start_infra).
        "--http-proxy=false",
        "--init",
        f"--pids-limit={int(settings.agent_pids)}",
        f"--memory={settings.agent_memory}",
        f"--memory-swap={settings.agent_memory}",
        f"--cpus={settings.agent_cpus}",
        f"--oom-score-adj={int(settings.oom_score_adj)}",
    ]
    if cgroup_parent:
        flags.append(f"--cgroup-parent={cgroup_parent}")
    return flags


REQUIRED = ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--userns=keep-id",
            "--http-proxy=false", "--read-only-tmpfs=false")
REQUIRED_PREFIX = ("--pids-limit=", "--memory=", "--memory-swap=", "--oom-score-adj=")
FORBIDDEN_EXACT = {"--privileged", "-P", "--publish-all", "-v", "--volume", "--device", "--cap-add",
                   "--network", "--net", "--pid", "--ipc", "--uts", "--cgroupns", "--userns",
                   "--security-opt", "--mount", "-p", "--publish", "--add-host", "--env", "-e",
                   "--volumes-from", "--pod", "--group-add", "--env-file"}
FORBIDDEN_PREFIX = ("--privileged=", "--cap-add=", "--device=", "--volume=", "-v=", "--publish=",
                    "--volumes-from=", "--pod=", "--group-add=", "--env-file=", "--pid=", "--ipc=",
                    "--uts=", "--cgroupns=", "--env-host", "--systemd=", "--userns=",
                    # each of these undoes part of the posture without touching a required flag
                    "--user", "--oom-kill-disable", "--runtime", "--cgroups", "--annotation=run.oci.")
# podman takes the LAST value of a repeated flag, so a required flag being present proves nothing if a weaker
# copy follows it. Every occurrence of these options must carry the fixed value.
SINGLE_VALUE = {"--cap-drop": "ALL", "--read-only": None, "--http-proxy": "false", "--read-only-tmpfs": "false"}


def _split(o):
    """(name, value or None) of a `--flag[=value]` option."""
    name, eq, val = o.partition("=")
    return name, (val if eq else None)


def audit(argv, *, allowed_mount_srcs, allowed_mount_dsts, networks, tmpfs_dirs=("/tmp",), allowed_sockets=(),
          mask_file=None):
    """Refuse any argv that weakens the fixed hardening. `argv` starts after `podman run` and is the options
    followed by the image, as every caller builds it (`opts + [image]`); the command after the image is not
    part of it."""
    # The image is the LAST element, taken by position (so `--label x --privileged img` cannot pass `x` off as
    # the image). A bare value before it is refused, as is a short option, which the checks below cannot read.
    if not argv or argv[-1].startswith("-"):
        raise AgentboxError("audit: no image at the end of the podman argv")
    opts = list(argv[:-1])
    for o in opts:
        if not o.startswith("-"):
            raise AgentboxError(f"audit: bare value {o!r} in the options; write every option as --flag=value")
        if not o.startswith("--") and o not in FORBIDDEN_EXACT:
            raise AgentboxError(f"audit: short option {o}; write the long form as --flag=value")
    for flag in REQUIRED:
        if flag not in opts:
            raise AgentboxError(f"audit: missing {flag}")
    for p in REQUIRED_PREFIX:
        if not any(o.startswith(p) for o in opts):
            raise AgentboxError(f"audit: missing {p}...")
    _audit_values(opts)
    for o in opts:
        if o in FORBIDDEN_EXACT:
            raise AgentboxError(f"audit: {o} must be written as {o}=<value>")
        if o in ("--userns=keep-id", "--read-only-tmpfs=false", "--security-opt=no-new-privileges"):
            continue
        if o.startswith(FORBIDDEN_PREFIX):
            raise AgentboxError(f"audit: forbidden option {o}")
        if o.startswith("--security-opt="):
            raise AgentboxError(f"audit: forbidden option {o}")
        if o.startswith(("--network=", "--net=")):
            val = o.split("=", 1)[1]
            # No `none` escape: every session is a networked one (docs/decisions.md, "5 November 2026 -- D-E9:
            # there is one kind of session").
            if val not in networks:
                raise AgentboxError(f"audit: network {val!r} is not a session network")
        if o.startswith("--mount="):
            _audit_mount(o[len("--mount="):], allowed_mount_srcs, allowed_mount_dsts, allowed_sockets, mask_file)
        if o.startswith("--tmpfs="):
            dst, _, tmpfs_opts = o[len("--tmpfs="):].partition(":")
            if os.path.normpath(dst) == "/dev/shm" or dst.startswith("/dev/"):
                # The one tmpfs outside the caller's dirs, and only as fixed_flags writes it: not larger, not
                # executable, not with devices or setuid.
                if o != SHM_TMPFS:
                    raise AgentboxError(f"audit: {o} is not the fixed /dev/shm ({SHM_TMPFS})")
                continue
            if dst not in tmpfs_dirs:
                raise AgentboxError(f"audit: unexpected tmpfs {o}")
            if "notmpcopyup" not in tmpfs_opts.split(","):
                raise AgentboxError(f"audit: tmpfs {dst} needs notmpcopyup (copy-up would copy what it hides)")
    return True


def _audit_values(opts):
    """Every copy of a required flag carries the fixed value, and the limits are real limits:
    `--read-only=false`, `--cap-drop=NONE`, `--pids-limit=-1` or `--memory-swap=-1` after the fixed
    flags would win, because podman keeps the last one. Raises AgentboxError."""
    values = {}
    for o in opts:
        name, val = _split(o)
        if name in SINGLE_VALUE and val != SINGLE_VALUE[name]:
            want = name if SINGLE_VALUE[name] is None else f"{name}={SINGLE_VALUE[name]}"
            raise AgentboxError(f"audit: {o} would override {want}; the fixed hardening must win")
        if name in ("--pids-limit", "--memory", "--memory-swap", "--oom-score-adj"):
            values.setdefault(name, set()).add(val)
    for name, vals in values.items():
        if len(vals) != 1:
            raise AgentboxError(f"audit: {name} given more than once with different values ({sorted(vals)}); "
                                "the fixed limit must be the only one")
    pids, oom = values["--pids-limit"].pop(), values["--oom-score-adj"].pop()
    if not pids.isdigit() or int(pids) < 1:
        raise AgentboxError(f"audit: --pids-limit={pids} is not a limit; it must be a positive number")
    if not oom.isdigit():
        raise AgentboxError(f"audit: --oom-score-adj={oom} must be 0 or more (an agent is killed before the host)")
    if values["--memory-swap"] != values["--memory"]:
        raise AgentboxError("audit: --memory-swap must equal --memory (no swap on top of the memory limit)")


def _audit_mount(spec, allowed, allowed_dsts, allowed_sockets=(), mask_file=None):
    """Refuse a `--mount` spec unless it is a clean bind (or notmpcopyup tmpfs) inside the session's grants, with
    masks read-only and no socket but sockguard's."""
    fields = dict(f.split("=", 1) if "=" in f else (f, "") for f in spec.split(","))
    kind = fields.get("type")
    dst = fields.get("dst") or fields.get("destination") or fields.get("target") or ""
    if not dst.startswith("/") or os.path.normpath(dst) != dst or "/../" in dst + "/":
        raise AgentboxError(f"audit: mount destination {dst!r} is not a clean absolute path")
    if not any(inside(dst, a) for a in allowed_dsts):
        raise AgentboxError(f"audit: mount destination {dst} is outside the session's grants")
    if kind == "tmpfs":
        # podman copies what is under a tmpfs into it by default, which would un-hide a masked directory
        if "notmpcopyup" not in fields:
            raise AgentboxError(f"audit: tmpfs mount {fields.get('dst')} needs notmpcopyup")
        return
    if kind != "bind":
        raise AgentboxError(f"audit: mount type {kind!r} not allowed")
    src = fields.get("src") or fields.get("source") or ""
    # A mask is a read-only bind of the session's one empty file (not /dev/null: a character device in the
    # project tree breaks rootless builds).
    if mask_file and os.path.realpath(src) == os.path.realpath(mask_file):
        if "ro" not in fields:
            raise AgentboxError("audit: masks must be read-only")
    real = os.path.realpath(src)
    if not any(inside(real, a) for a in allowed):
        raise AgentboxError(f"audit: bind source {src} is outside the session's grants")
    # The only socket a sandbox may get is sockguard's; a raw podman socket would bypass it.
    try:
        is_socket = stat.S_ISSOCK(os.stat(real).st_mode)
    except FileNotFoundError:
        is_socket = False            # nothing there to be a socket; podman rejects a missing source itself
    except OSError as e:
        raise AgentboxError(f"audit: cannot stat bind source {src} ({e}), so it cannot be confirmed not to "
                            "be a socket")
    if is_socket and real not in [os.path.realpath(x) for x in allowed_sockets]:
        raise AgentboxError(f"audit: bind source {src} is a socket other than sockguard's")
    for bad in ("propagation", "bind-propagation", "relabel"):
        if bad in fields:
            raise AgentboxError(f"audit: mount option {bad} not allowed")
