"""The project registry: projects.toml, read with tomllib and written by a small emitter."""
import contextlib
import fcntl
import os
import re
import secrets
import sys
import threading

from . import projectkeys
from .config import load_toml
from .errors import AgentboxError
from .fsutil import write_private

# \Z, not $: $ also matches before a trailing newline.
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}\Z")

# Every key a project may carry, derived from the one settings table (projectkeys.KEYS) -- preset-resolvable
# settings included, since any of them may be written here as an override.
PATH_KEYS = ("root", "data_ro", "data_rw")
PROJECT_KEYS = projectkeys.PROJECT_KEYS


def load(path):
    """{name: entry} from projects.toml; {} when the file does not exist. Raises AgentboxError for an empty
    (truncated) file or one whose shape is not a table of project tables. Values are not validated here."""
    if not os.path.exists(path):
        return {}
    if os.path.getsize(path) == 0:
        # save() always writes a header, so an empty file is a truncated one; reading it as "no projects"
        # would let the next add overwrite every registration.
        raise AgentboxError(f"{path} is empty, so it was probably truncated; restore it from a backup, or "
                            "delete it if you really have no projects registered")
    doc = load_toml(path)
    projects = doc.get("project", {})
    # A hand edit can make `project` a scalar, or an entry a bare value; every reader then dies on `.get`
    # somewhere far from the file. Refuse here, naming the file and the entry.
    if not isinstance(projects, dict):
        raise AgentboxError(f"{path}: `project` must be a table of projects ([project.<name>] sections)")
    for name, entry in projects.items():
        if not isinstance(entry, dict):
            raise AgentboxError(f"{path}: project {name!r} is not a table; write it as a "
                                f"[project.{name}] section")
    return dict(projects)


# lock path -> depth for this thread, so a locked command can call another locked helper (flock is per fd)
_local = threading.local()


@contextlib.contextmanager
def locked(path):
    """Hold the registry's edit lock (an flock on `<registry>.lock`, next to it) for a load-modify-save, so two
    commands editing it at once -- `ab project set` here, `ab deploy` storing its address there -- cannot lose
    an update. Re-entrant within one thread (the depth is per thread; another
    thread of this process takes the flock on its own fd, and waits). Readers take no lock: save() replaces
    the file atomically."""
    lock = path + ".lock"
    _held = _local.__dict__.setdefault("held", {})
    if _held.get(lock):
        _held[lock] += 1
        try:
            yield
        finally:
            _held[lock] -= 1
        return
    os.makedirs(os.path.dirname(lock) or ".", mode=0o700, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"agentbox: waiting for another command editing {path} to finish", file=sys.stderr)
            fcntl.flock(fd, fcntl.LOCK_EX)
        _held[lock] = 1
        try:
            yield
        finally:
            _held.pop(lock, None)
    finally:
        os.close(fd)          # releases the flock


def _quote(s):
    """`s` as a TOML basic string; TypeError for a non-string."""
    if not isinstance(s, str):
        raise TypeError(f"registry values must be strings, got {s!r}")
    out = s.replace("\\", "\\\\").replace('"', '\\"')
    out = "".join(c if c >= " " else f"\\u{ord(c):04x}" for c in out)
    return f'"{out}"'


def _key(k):
    """A bare key when TOML allows one, else a quoted one (validate_entry refuses unknown keys anyway)."""
    return k if isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9_-]+", k) else _quote(k)


def _value(v):
    """`v` (bool, int, str, list or dict) as a TOML value; TypeError for anything else."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return _quote(v)
    if isinstance(v, list):
        return "[" + ", ".join(_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_quote(k)} = {_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(f"cannot write {v!r}")


def dump(projects):
    """The registry file's text for `projects`, header included. Raises AgentboxError for a bad project name."""
    lines = [
        "# agentbox project registry -- written by `ab project add` / `ab project set`.",
        "#",
        "# Prefer `ab project set <name> ...`: it re-runs every check (preset ceiling, grant overlap,",
        "# grantcheck, git-history secrets), refuses while a session for the project is live, and prints",
        "# what changed. A hand edit is still validated when it is used -- `ab project show`, `ab session start` and",
        "# the next `ab project set` all refuse an entry with an unknown key or a bad value -- but nothing",
        "# tells you until then.",
        "",
    ]
    for name in sorted(projects):
        if not NAME.fullmatch(name):
            raise AgentboxError(f"bad project name {name!r}")
        lines.append(f"[project.{name}]")
        for k, v in projects[name].items():
            lines.append(f"{_key(k)} = {_value(v)}")
        lines.append("")
    return "\n".join(lines)


def save(path, projects):
    """Write `projects` to `path` atomically (0600, fsynced, then renamed). Nothing is written if `dump` refuses."""
    text = dump(projects)                 # before anything is touched: a bad name writes nothing
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    # A unique temporary per write, so two writers' renames cannot take each other's file away.
    suffix = f".{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        write_private(path, text, tmp_suffix=suffix)
    except BaseException:
        # a unique name is never reused, so a failed write (disk full, an interrupt) would leave it for good
        try:
            os.unlink(path + suffix)
        except OSError:
            pass
        raise


def check_name(name):
    """Raise AgentboxError unless `name` is a valid project name."""
    if not NAME.fullmatch(name or ""):
        raise AgentboxError(f"project name {name!r}: use lower-case letters, digits, '-' or '_' (max 40)")
