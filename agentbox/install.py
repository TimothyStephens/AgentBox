"""`make install`: put the launcher on PATH as `agentbox`, with `ab` as an alias.

Writes <bindir>/agentbox (a two-line shell launcher for this checkout, marked as ours) and <bindir>/ab, a
symlink to it. It never overwrites an `ab` or `agentbox` that is not ours (ApacheBench installs `ab`), and
it says when another `ab` earlier on PATH would shadow ours, or ours would shadow one later on PATH.

The launcher runs the interpreter `make install` ran under, by absolute path, as `python -P -s -m agentbox` with
PYTHONPATH set to the checkout alone, so nothing an agent leaves in the current directory is imported on the
host. See docs/decisions.md, "30 Nov 2026: the launcher runs a pinned interpreter with the current directory off
sys.path (review 30 Nov, #3)".
"""
import argparse
import os
import shlex
import shutil
import sys

MARKER = "# agentbox launcher, installed by `make install`"


def launcher(repo, python=None):
    """The launcher script's text for checkout `repo`, run by `python` (default this interpreter)."""
    python = python or sys.executable
    return (f"#!/bin/sh\n{MARKER} from {repo}\n"
            f"exec env PYTHONPATH={shlex.quote(repo)} {shlex.quote(python)} -P -s -m agentbox \"$@\"\n")


def grants_holding(repo, registry_path):
    """[(project, grant)] for each registered project whose grant (root, data_rw) holds the checkout. A session
    of such a project can edit the launcher, and its uncommitted edits run on the host at the next `ab`. Never
    raises: an unreadable registry is a missing note, not a failed install."""
    try:
        from . import registry
        projects = registry.load(registry_path)
    except Exception:
        return []
    real = os.path.realpath(repo)
    out = []
    for name, entry in sorted(projects.items()):
        grants = [entry.get("root")] + list(entry.get("data_rw") or [])
        for g in grants:
            if isinstance(g, str) and g:
                gr = os.path.realpath(os.path.expanduser(g))
                if real == gr or real.startswith(gr.rstrip("/") + "/"):
                    out.append((name, g))
    return out


def interpreter_root(python):
    """What a pinned interpreter imports from beyond the standard library even under `-P -s`: its virtual
    environment's directory (site-packages and their `.pth` files) when it is a venv's, else the binary."""
    venv = os.path.dirname(os.path.dirname(os.path.abspath(python)))
    return venv if os.path.isfile(os.path.join(venv, "pyvenv.cfg")) else os.path.abspath(python)


def runtime_note(flags=None, env=None):
    """A line for stderr when `ab` runs on the host without `-P -s` (a launcher from before they were added, or
    `python3 -m agentbox` by hand): the current directory and user site-packages are then importable. None
    inside a session or when both flags are set."""
    flags = sys.flags if flags is None else flags
    env = os.environ if env is None else env
    if env.get("AGENTBOX_SESSION") or (flags.safe_path and flags.no_user_site):
        return None
    return ("agentbox: note: running without `-P -s`, so a module in the current directory or user site-packages "
            "can be imported on the host; `make install` writes a launcher that runs with both")


def ours(path, bindir):
    """True if `path` is our launcher, or a symlink to our launcher in bindir."""
    if os.path.islink(path):
        return os.path.realpath(path) == os.path.realpath(os.path.join(bindir, "agentbox")) and \
            ours(os.path.join(bindir, "agentbox"), bindir)
    try:
        with open(path, errors="replace") as f:
            return MARKER in f.read(4096)
    except OSError:
        return False


def install(bindir, repo, out=sys.stdout, path_env=None, python=None, registry_path=None):
    """Write <bindir>/agentbox and the <bindir>/ab symlink for `repo`, and print notes to `out` (shadowing on
    PATH, a checkout inside a grant). Raises SystemExit inside a session, below Python 3.11, or when an `ab` or
    `agentbox` that is not ours is in the way."""
    if os.environ.get("AGENTBOX_SESSION"):
        # Host-only: inside a session ~/.local/bin is a throwaway home, so an install would only look done.
        raise SystemExit(f"host-only target; run on the host (this is agentbox session "
                         f"{os.environ['AGENTBOX_SESSION']})")
    bindir, repo = os.path.abspath(os.path.expanduser(bindir)), os.path.abspath(repo)
    python = os.path.abspath(python or sys.executable)
    if sys.version_info < (3, 11) and python == os.path.abspath(sys.executable):
        raise SystemExit(f"{python} is Python {sys.version.split()[0]}; agentbox needs 3.11 or later "
                         "(tomllib, and `-P` to keep the current directory off sys.path)")
    target, alias = os.path.join(bindir, "agentbox"), os.path.join(bindir, "ab")
    for p in (target, alias):
        if os.path.lexists(p) and not ours(p, bindir):
            what = os.readlink(p) if os.path.islink(p) else "a file"
            raise SystemExit(f"refusing to overwrite {p} ({what}): it is not agentbox's launcher. Remove or "
                             "rename it yourself if it should go (ApacheBench installs `ab`, for one).")
    os.makedirs(bindir, exist_ok=True)
    tmp = target + ".new"
    with open(tmp, "w") as f:
        f.write(launcher(repo, python))
    os.chmod(tmp, 0o755)
    os.replace(tmp, target)
    if not os.path.islink(alias):
        if os.path.lexists(alias):
            os.unlink(alias)                     # our own old copy
        os.symlink("agentbox", alias)
    print(f"installed {target} and {alias} -> agentbox (running {repo} with {python})", file=out)
    if registry_path is None:
        try:
            from . import config
            registry_path = config.load().registry_path
        except Exception:
            registry_path = ""
    for name, grant in grants_holding(repo, registry_path) if registry_path else []:
        print(f"WARNING: {repo} is inside the grant {grant} of project {name!r}. A session of that project can "
              "edit this checkout, and whatever it leaves there, committed or not, runs on the host the next "
              "time you run `ab`. Install from a checkout no project's grant holds (a clone you pull into).",
              file=out)
    interp = interpreter_root(python)
    for name, grant in grants_holding(interp, registry_path) if registry_path else []:
        print(f"WARNING: the interpreter {python} ({interp}) is inside the grant {grant} of project {name!r}. A "
              "session of that project can change what it imports (a .pth file in its site-packages runs even "
              "under -P -s), and that runs on the host at every `ab`. Install with an interpreter outside every "
              "grant, e.g. run `make install` with no virtual environment active.", file=out)
    path_env = os.environ.get("PATH", "") if path_env is None else path_env
    dirs = [os.path.abspath(os.path.expanduser(d)) for d in path_env.split(os.pathsep) if d]
    if bindir not in dirs:
        print(f"note: {bindir} is not on PATH; add it to use `agentbox` and `ab`", file=out)
    found = shutil.which("ab", path=path_env)
    others = [d for d in dirs if d != bindir and os.path.exists(os.path.join(d, "ab"))]
    if found and os.path.realpath(found) != os.path.realpath(target):
        print(f"note: `ab` on PATH is {found}, not agentbox; use `agentbox` or put {bindir} first", file=out)
    elif others:
        print(f"note: agentbox's `ab` shadows {os.path.join(others[0], 'ab')} on PATH", file=out)


def main(argv=None):
    """`python3 -m agentbox.install [--bindir DIR] [--repo DIR]`."""
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--bindir", default="~/.local/bin")
    p.add_argument("--repo", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    a = p.parse_args(argv)
    install(a.bindir, a.repo)


if __name__ == "__main__":
    main()
