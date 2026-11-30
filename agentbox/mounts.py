"""The filesystem plan for a session: grants, read-only overlays, secret masks and the dev swap.

Everything mounts at its real host path, so paths inside and outside the sandbox agree.
Masks are computed once, at session start.
"""
import errno
import fnmatch
import os
import re
import stat
import subprocess
from dataclasses import dataclass, field

from .errors import AgentboxError
from .fsutil import inside, write_private

# The one list of secret file NAMES: the masks hide them, grantcheck (SECRET_FILES) and the history check look
# for them, and a swap target must be one. Widened 16 Nov (review item 28) from `.env`/`.env.*`/`*.pem`/`*.key`:
# `*.env` (prod.env), `.netrc`/`.pgpass` (plaintext passwords by convention), `*.p12`/`*.pfx`/`*.jks` (key stores).
# Exact names only in MASK_EXEMPT: a committed example under another name (`example.env`) is masked.
MASK_FILES = (".env", ".env.*", "*.env", ".netrc", ".pgpass", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks")
MASK_EXEMPT = (".env.example", ".env.sample", ".env.template", ".env.dev")
# MASK_FILES as one compiled pattern: `_masked` runs once per file of every grant, several times per session
# start, and a fnmatch call per pattern was about 1-1.4 s of a 20 000-file grant (tests/perf, 16 Nov).
_MASK_RE = re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in MASK_FILES))
MASK_DIRS = ("secrets",)
WALK_SKIP = (".git", "node_modules", ".venv", "venv", "__pycache__")
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml",
                 "podman-compose.yml", "podman-compose.yaml")
DEFAULT_SWAP = {".env": ".env.dev"}
# The env-file names among MASK_FILES: what the `data_env` project setting unmasks, in the project root grant
# only, for an agent the user trusts with real secrets (decisions.md, 19 Nov 2026). `.netrc`, `.pgpass`, the
# key files and `secrets/` stay masked under it, as does every env file in a data grant.
ENV_FILES = (".env", ".env.*", "*.env")
_ENV_RE = re.compile("|".join(f"(?:{fnmatch.translate(p)})" for p in ENV_FILES))
# The live-data directory the `data_bind` project setting leaves visible and writable: `<root>/data`.
DATA_DIR = "data"


@dataclass(frozen=True)
class Mount:
    kind: str          # bind | mask | tmpfs
    dst: str
    src: str = ""
    ro: bool = False

    def podman_arg(self, mask_file=None):
        if self.kind == "bind":
            return f"--mount=type=bind,src={self.src},dst={self.dst}" + (",ro" if self.ro else "")
        if self.kind == "mask":
            # An empty regular file, read-only: it reads empty and cannot be written. Not /dev/null: a
            # character device in the tree breaks a rootless `podman build` of that directory (found in step 5).
            if not mask_file:
                raise ValueError("a mask needs the session's empty mask file")
            return f"--mount=type=bind,src={mask_file},dst={self.dst},ro"
        if self.kind == "tmpfs":
            return f"--mount=type=tmpfs,dst={self.dst},tmpfs-mode=0700,U=true,notmpcopyup" + (",ro" if self.ro else "")
        raise ValueError(self.kind)


@dataclass
class Plan:
    mounts: list
    create_dirs: list      # host dirs to create before start (mount points)
    create_files: list     # host files to create (mode 0600) before start
    notes: list
    # The directory listings plan() read, for grantcheck.preflight to walk the same snapshot (see Tree). Not
    # part of the plan's value: never compared, never shown, dropped once the scan has used it.
    tree: object = field(default=None, compare=False, repr=False)


class Tree:
    """One `os.scandir` listing per directory, shared by every walk of one session start's tree work.

    The plan's walks (find_git_dirs, the secret, user and hard-link masks, the compose covers) and grantcheck's
    scan each walked the whole grant on their own: four walks of every directory, plus an `islink` per
    subdirectory in each, and the first walk paid the cold dentry cache (19 Nov, toulmin-build). Each now asks
    this object for a directory's listing; the first ask reads it, every later one gets the same answer, so
    two consumers cannot see two different trees. The skip rules stay with each consumer: `walk` prunes
    nothing but what `os.walk(top, followlinks=False)` prunes (symlinks), and the listing reads lazily, so a
    directory no consumer enters (`node_modules`) is never read.

    A listing is os.walk's split of the entries: `dirs` are entries whose `is_dir()` (following a symlink) is
    true, `files` the rest, in scandir order; `links` the names that are symlinks, from the entry's d_type
    (`is_symlink()`), so no consumer needs a separate `islink`. A directory that cannot be listed (or whose
    listing fails part way, as os.walk treats it) is recorded with its error and yields nothing, exactly as
    os.walk skips it. Nothing is stat'ed here beyond what is_dir/is_symlink need: the consumers that need an
    lstat (grantcheck per file, hardlink_masks when a covered file has other links) still make it."""

    def __init__(self):
        self._listings = {}

    def listing(self, top):
        """(dirs, files, links, error) for one directory; read once, then served from the cache."""
        got = self._listings.get(top)
        if got is None:
            got = self._listings[top] = self._read(top)
        return got

    @staticmethod
    def _read(top):
        dirs, files, links = [], [], set()
        try:
            with os.scandir(top) as it:
                for entry in it:
                    try:
                        is_dir = entry.is_dir()
                    except OSError:
                        is_dir = False                     # os.walk's answer too
                    (dirs if is_dir else files).append(entry.name)
                    try:
                        if entry.is_symlink():
                            links.add(entry.name)
                    except OSError:
                        pass                               # os.path.islink says False on an error
        except OSError as e:
            return (), (), frozenset(), e
        return tuple(dirs), tuple(files), frozenset(links), None

    def walk(self, top, onerror=None):
        """`os.walk(top, topdown=True, followlinks=False, onerror=onerror)` over the cached listings: the same
        triples in the same order, and pruning `dirnames` in place works the same way."""
        stack = [top]
        while stack:
            top = stack.pop()
            dirs, files, links, err = self.listing(top)
            if err is not None:
                if onerror is not None:
                    onerror(err)
                continue
            dirnames = list(dirs)
            yield top, dirnames, list(files)
            for d in reversed(dirnames):
                if d not in links:
                    stack.append(os.path.join(top, d))


def effective_swap(stored=None):
    """The dev-swap map a session uses: the project's own entries ON TOP OF the default `.env` -> `.env.dev`.

    A stored swap used to REPLACE the default (audit F-12), so adding one `.env.local` mapping silently
    stopped `.env.dev` standing in for `.env` -- the mapping every `ab project init` project is built around. A
    stored entry for the same target still wins. Idempotent, so it is safe at every boundary that reads a
    swap (load_project, grantcheck.preflight, the history scan, and the plan itself)."""
    return {**DEFAULT_SWAP, **(stored or {})}


def _masked(name):
    """Would the secret masks hide a file with this name?

    There used to be a `name in swap_targets` arm here, so a swap target was masked whatever it was called.
    Since F6 every target must itself be a masked name, so the pattern test below already answers True --
    the arm could not change an answer (deadness pinned by test_projectkeys.SwapTargetsAreAlwaysMaskedNames)."""
    if name in MASK_EXEMPT:
        return False
    return _MASK_RE.match(name) is not None


def env_file(name):
    """Is this one of the env-file names `data_env` unmasks (`.env`, `.env.*`, `*.env`, less MASK_EXEMPT)?"""
    return name not in MASK_EXEMPT and _ENV_RE.match(name) is not None


def data_dir(root):
    """`<root>/data`: what `data_bind` leaves visible and writable, out of the backup and the live-data checks."""
    return os.path.join(root, DATA_DIR)


def _walk(grant, skip_rel, tree):
    skip_abs = {os.path.normpath(os.path.join(grant, s)) for s in skip_rel}
    for dirpath, dirnames, filenames in tree.walk(grant):
        links = tree.listing(dirpath)[2]
        keep = []
        for d in dirnames:
            if d in WALK_SKIP or d in links or os.path.join(dirpath, d) in skip_abs:
                continue
            keep.append(d)
        dirnames[:] = sorted(keep)
        yield dirpath, dirnames, sorted(filenames)


def secret_mounts(grant, *, ro, skip_rel=(), swap=None, notes=None, real_env=False, tree=None):
    """Masks and dev-swap mounts for one grant. Returns (mounts, files_to_create).

    `real_env` (the project root under `data_env = "on"`): the env files (`env_file`) are neither masked nor
    swapped, so the agent sees the real ones; every other masked name stays masked.

    A missing swap target is created empty (0600) as the mount point -- documented since 29 Sep -- but only in
    a read-write grant: a read-only grant is not ours to write into, so there the swap is skipped and noted
    (nothing is hidden by skipping it: there is no real file). A target that exists as something other than
    a regular file or symlink (a `.env/` directory, a FIFO) cannot take a file bind; it is skipped and noted
    instead of failing `podman run` (item 37). `tree`: the start's shared listings (Tree), or a fresh one."""
    tree = tree if tree is not None else Tree()
    swap = effective_swap(swap)
    if real_env:
        swap = {t: d for t, d in swap.items() if not env_file(t)}
    notes = notes if notes is not None else []
    mounts, create = [], []
    for dirpath, dirnames, filenames in _walk(grant, skip_rel, tree):
        links = tree.listing(dirpath)[2]
        for d in list(dirnames):
            if d in MASK_DIRS:
                mounts.append(Mount("tmpfs", os.path.join(dirpath, d)))
                dirnames.remove(d)
        present = set(filenames)
        handled = set()
        for target, dev in swap.items():
            if dev in present and dev not in links:
                dst = os.path.join(dirpath, target)
                if os.path.lexists(dst) and not (os.path.islink(dst) or os.path.isfile(dst)):
                    notes.append(f"{dst} is not a regular file, so {dev} is not shown in its place")
                    continue
                if not os.path.lexists(dst):
                    if ro:
                        notes.append(f"{dst} does not exist and {grant} is read-only, so {dev} is not shown "
                                     f"at {target} there (nothing is created in a read-only grant)")
                        continue
                    create.append(dst)
                mounts.append(Mount("bind", dst, os.path.join(dirpath, dev), ro=ro))
                handled.add(target)
        for fn in filenames:
            # The name test first: it is a regex, the two file-type tests are a stat each, and nearly every
            # file in a tree is not a mask candidate (two stats per file were 45% of a session's mask plan on
            # a 100k-file Rust tree, 17 Nov).
            if fn in handled or not _masked(fn) or (real_env and env_file(fn)):
                continue
            full = os.path.join(dirpath, fn)
            if fn in links or not os.path.isfile(full):
                continue
            mounts.append(Mount("mask", full))
    return mounts, create


def mask_is_path(entry):
    """A `mask` entry is a root-relative PATH when it starts with `./` or contains a '/'; otherwise a NAME."""
    return entry.startswith("./") or "/" in entry


def user_masks(grant, *, root, mask, skip_rel=(), notes=None, tree=None):
    """The project's own masks (the `mask` setting) in one grant. Returns (mounts, dirs_to_create).

    A NAME covers every file or directory of that name the walk finds -- the secret masks' own walk, so
    `mask_skip` folders are not searched and symlinks are not followed. A PATH covers exactly that path under
    the ROOT, when it lies in this grant. A directory becomes an empty read-only tmpfs, anything else the
    empty mask file. A path that does not exist yet is created as a directory and covered, so a mask added
    ahead of the data does not silently do nothing (docs/agentbox-masked-paths.md §4). A grant root itself
    is never masked: that would hide the whole grant."""
    notes = notes if notes is not None else []
    names = {m for m in mask if not mask_is_path(m)}
    out, create = [], []
    for rel in (m for m in mask if mask_is_path(m)):
        full = os.path.normpath(os.path.join(root, rel))
        if not inside(full, grant) or full == grant:
            continue
        # `inside` is lexical: through a symlinked parent (`link -> ../outside`) the path is somewhere else, and
        # creating it made a directory outside the grant (review 21 Nov, #27c). Not masked: what it reaches
        # is not mounted from here, and the real path, if it is in a grant, can be masked by that name.
        real_parent = os.path.realpath(os.path.dirname(full))
        if not inside(real_parent, os.path.realpath(grant)):
            notes.append(f"mask {rel}: {os.path.dirname(full)} is a symlink to {real_parent}, outside the grant; "
                         "not masked and nothing created (mask the real path instead)")
            continue
        if os.path.islink(full):
            notes.append(f"{full} is a symlink; the mask covers this path, not what it points to")
            out.append(Mount("mask", full))
        elif os.path.isdir(full):
            out.append(Mount("tmpfs", full, ro=True))
        elif os.path.lexists(full):
            out.append(Mount("mask", full))
        else:
            create.append(full)
            out.append(Mount("tmpfs", full, ro=True))
            notes.append(f"{full} does not exist yet; created empty and masked")
    if names:
        for dirpath, dirnames, filenames in _walk(grant, skip_rel, tree if tree is not None else Tree()):
            for d in list(dirnames):
                if d in names:
                    out.append(Mount("tmpfs", os.path.join(dirpath, d), ro=True))
                    dirnames.remove(d)
            for fn in filenames:
                if fn in names:
                    out.append(Mount("mask", os.path.join(dirpath, fn)))
    return out, create


def _is_git_dir(path):
    """A git directory (a repo's .git, a separate git dir, or a bare repo): HEAD, config, objects/, refs/."""
    return all(os.path.isfile(os.path.join(path, f)) for f in ("HEAD", "config")) and \
        all(os.path.isdir(os.path.join(path, d)) for d in ("objects", "refs"))


def _is_worktree_git_dir(path):
    """A linked worktree's own git dir (`<repo>/.git/worktrees/<name>`): HEAD, commondir and gitdir, no objects of
    its own. Its hooks are the common dir's; its `config.worktree` is its own (19 Nov 2026)."""
    return all(os.path.isfile(os.path.join(path, f)) for f in ("HEAD", "commondir", "gitdir"))


def _common_dir(g):
    """The git dir whose config and hooks `g` shares: itself, or what its `commondir` names."""
    try:
        with open(os.path.join(g, "commondir")) as f:
            return os.path.realpath(os.path.join(g, f.read().strip()))
    except OSError:
        return g


def _worktree_config_on(common):
    """Does git read `config.worktree` files for this repository (`extensions.worktreeConfig`)? Unreadable or
    unparseable counts as yes: covering a file git ignores costs nothing, missing one it reads is the gap."""
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    try:
        p = subprocess.run(["git", "config", "--file", os.path.join(common, "config"), "--type=bool", "--get",
                            "extensions.worktreeConfig"], capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return True
    if p.returncode == 1 and not p.stdout.strip():
        return False                          # not set
    return p.returncode != 0 or p.stdout.strip() == "true"


def _gitfile_target(path):
    """The git dir a `.git` file points to (`gitdir: <path>`), resolved, or None when it is not a gitdir
    pointer. Refuses when the file cannot be READ: that would leave the repository it names uncovered, so
    its hooks and config would be writable in the session and nothing would say so (audit F-10's class)."""
    try:
        # bytes, decoded as the file system names are: git takes any bytes, and a `.git` file that is not UTF-8
        # raised UnicodeDecodeError out of the plan and the grant scan (review 23 Nov, #12)
        with open(path, "rb") as f:
            line = os.fsdecode(f.readline()).strip()
    except OSError as e:
        raise AgentboxError(f"{path}: cannot read this .git file ({e}), so the git directory it names "
                            "cannot be covered read-only; fix its permissions or move it out of the grant")
    if not line.startswith("gitdir:"):
        return None
    target = line[len("gitdir:"):].strip()
    return os.path.realpath(os.path.join(os.path.dirname(path), target))


def find_git_dirs(grant, skip_rel=(), tree=None, work_trees=None, errors=None):
    """Every git directory reachable from the grant: .git dirs of nested repos, the targets of .git files
    (worktrees, submodule checkouts, --separate-git-dir), bare repos, and submodule git dirs under modules/,
    plus each one's commondir. Returns (set of real paths, [(checkout, target outside this grant)]).
    `tree`: the start's shared listings (Tree), or a fresh one. `work_trees`, when given, is filled with
    {git dir: the checkout whose `.git` file names it}, for `_git_work_tree` (review 21 Nov, #4). `errors`,
    when given (a list), collects (path, message) for each `.git` file that cannot be read, and the walk goes
    on; without it the first one raises (review 23 Nov, #12)."""
    tree = tree if tree is not None else Tree()
    found, outside = set(), []
    skip_abs = {os.path.normpath(os.path.join(grant, s)) for s in skip_rel}

    def add(g):
        g = os.path.realpath(g)
        if g in found or not (_is_git_dir(g) or _is_worktree_git_dir(g)):
            return
        found.add(g)
        common = os.path.join(g, "commondir")
        if os.path.isfile(common):
            with open(common) as f:
                add(os.path.join(g, f.read().strip()))
        modules = os.path.join(g, "modules")
        if os.path.isdir(modules):
            for dirpath, _dirnames, filenames in tree.walk(modules):
                # "HEAD" in the listing first: _is_git_dir's isfile(HEAD) can only be true for a listed non-dir
                if dirpath != modules and "HEAD" in filenames and _is_git_dir(dirpath):
                    add(dirpath)

    for dirpath, dirnames, filenames in tree.walk(grant):
        links = tree.listing(dirpath)[2]
        dot = os.path.join(dirpath, ".git")
        if ".git" in dirnames and ".git" not in links:
            add(dot)
        elif ".git" in filenames and ".git" not in links:
            try:
                target = _gitfile_target(dot)
            except AgentboxError as e:
                if errors is None:
                    raise
                errors.append((dot, str(e)))
                target = None
            if target:
                if work_trees is not None:
                    work_trees.setdefault(os.path.realpath(target), dirpath)
                add(target)
                if not inside(target, grant):
                    outside.append((dirpath, target))
        if dirpath != grant and "HEAD" in filenames and _is_git_dir(dirpath):
            add(dirpath)                                    # a bare repo or separate git dir
        keep = []
        for d in dirnames:
            if d in WALK_SKIP or d in links or os.path.join(dirpath, d) in skip_abs:
                continue
            keep.append(d)
        dirnames[:] = keep
    return found, outside


CONFIG_PATH_KEYS = r"^(core\.hookspath|include\.path|includeif\..*\.path)$"
CONFIG_DEPTH = 8                 # include chains deeper than this are not something a repo does by accident


def git_config_paths(cfg, work):
    """[(key, path)] for every `core.hooksPath`, `include.path` and `includeIf.<cond>.path` a git config file
    sets, each resolved the way git resolves it: `~/` expanded; a relative hooksPath against the WORK tree
    (where hooks run), a relative include against the config file's own directory. Nothing is followed:
    `--file` turns includes off, so this is one file's own entries.

    git parses its own format (quoting, continuation lines, subsections); a hand parser would disagree with
    it exactly where an agent would want it to. Raises when the file cannot be read or parsed (git exits 128):
    a config the launcher cannot read is one whose hooks path it cannot cover (audit F-10's class)."""
    fix = "make it readable or move the repo out of the grant"
    try:
        with open(cfg, "rb"):
            pass                         # git exits 1 on a file it cannot open, the same as "no such key"
    except OSError as e:
        raise AgentboxError(f"{cfg}: cannot read this git config ({e.strerror}), so a hooks path or include it "
                            f"names cannot be checked or covered read-only; {fix}")
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    try:
        p = subprocess.run(["git", "config", "--file", cfg, "-z", "--get-regexp", CONFIG_PATH_KEYS],
                           capture_output=True, text=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise AgentboxError(f"{cfg}: cannot read this git config ({e}), so a hooks path or include it names "
                            f"cannot be checked or covered read-only; {fix}")
    if p.returncode == 1:
        return []
    if p.returncode != 0:
        raise AgentboxError(f"{cfg}: cannot read this git config ({p.stderr.strip()[-200:]}), so a hooks path or "
                            "include it names cannot be checked or covered read-only; fix it or move the repo out of "
                            "the grant")
    out = []
    for entry in p.stdout.split("\0"):
        if not entry:
            continue
        key, _, value = entry.partition("\n")
        value = os.path.expanduser(value)
        base = work if key == "core.hookspath" else os.path.dirname(cfg)
        out.append((key, os.path.normpath(os.path.join(base, value))))
    return out


def _git_work_tree(g, work_trees=None):
    """Where a git dir's hooks run, and so what a relative `core.hooksPath` is relative to: the checkout for a
    `.git` directory; the checkout whose `.git` file names it for a separate git dir or a submodule's under
    `.git/modules` (`work_trees`, from find_git_dirs); a linked worktree's own dir from its `gitdir` file; the
    git dir itself for a bare repo. A git dir not named `.git` was taken for a bare one, so the cover went on
    `<gitdir>/.husky` while git ran `<worktree>/.husky/pre-commit` (review 21 Nov, #4)."""
    if os.path.basename(g) == ".git":
        return os.path.dirname(g)
    if work_trees and g in work_trees:
        return work_trees[g]
    if _is_worktree_git_dir(g):
        try:
            with open(os.path.join(g, "gitdir")) as f:
                return os.path.dirname(os.path.join(g, f.read().strip()))
        except OSError:
            pass
    return g


def git_config_targets(g, work_trees=None):
    """Every path the covered configs of one git dir point at, following includes that lie inside the git
    dir's own tree of config files: [(config file, key, target)]. Raises when a config cannot be read."""
    work = _git_work_tree(g, work_trees)
    todo = [os.path.join(g, n) for n in ("config", "config.worktree")]
    if _is_worktree_git_dir(g) and not _is_git_dir(g):
        # A linked worktree has no `config` of its own: git there reads the common one, and resolves a relative
        # hooksPath in it against THIS worktree, so `.husky` runs `<worktree>/.husky/*`; read here only from
        # the common dir, that path went uncovered (review 23 Nov, #15).
        todo.append(os.path.join(_common_dir(g), "config"))
    seen, out = set(), []
    while todo and len(seen) < CONFIG_DEPTH * 2:
        cfg = todo.pop(0)
        if cfg in seen or not os.path.isfile(cfg) or os.path.islink(cfg):
            continue
        seen.add(cfg)
        for key, target in git_config_paths(cfg, work):
            out.append((cfg, key, target))
            if key != "core.hookspath" and os.path.isfile(target) and not os.path.islink(target):
                todo.append(target)          # an included file may itself set hooksPath or include more
    return out


def git_overlays(git_dirs, grants, ro_git_dirs=(), work_trees=None):
    """Read-only hooks/, config and config.worktree for every git dir that sits inside a writable grant,
    plus whatever those configs point at inside a grant: a `core.hooksPath` (husky's `.husky`, a repo's
    `.githooks`) is where the OWNER's git runs hooks from, and an `include.path` is config the owner's git
    reads, so a writable one would let a session plant a hook the read-only `.git/hooks` was meant to stop
    (review 16 Nov, item 15). A missing target is created empty and covered: it would otherwise be the
    agent's to create. A target outside every grant, or a symlink, is not covered here; `grantcheck` reports
    it, so the session refuses until it is accepted or the config is changed. A git dir outside every grant
    is not mounted, so the agent cannot reach it at all.

    `ro_git_dirs` are git dirs in READ-ONLY grants: they get no covers of their own (nothing there is
    writable), but their configs are read the same way, and a target they name inside a writable grant is
    covered (read-only root proposal, section 3). A config there that cannot be read refuses the plan, as it
    does in a writable grant: the launcher cannot tell whether it names a path in a writable grant (decision
    19 Nov 2026). With no writable grant at all there is nothing it could name, so it is not read."""
    mounts, create_dirs, create_files = [], [], []
    todo = [(g, False) for g in sorted(git_dirs)] + [(g, True) for g in sorted(ro_git_dirs)]
    for g, in_ro in todo:
        if in_ro:
            # nothing writable to name, or covered as one of the writable ones: only a git dir the writable
            # pass handled, i.e. one in git_dirs AND inside a writable grant. A repo in a data_ro grant nested in
            # the root is not walked as the root's (review 21 Nov, #7), and a worktree or `--separate-git-dir`
            # checkout in the root puts a read-only repo's git dir into git_dirs, where the writable pass skips
            # it as outside every writable grant: `g in git_dirs` alone left its config unread (review 23 Nov, #5).
            if not grants or (g in git_dirs and any(inside(g, gr) for gr in grants)):
                continue
            targets = git_config_targets(g, work_trees)  # raises on an unreadable config: refused, as in a writable grant
        else:
            if not any(inside(g, gr) for gr in grants):
                continue
            if not _is_worktree_git_dir(g) or _is_git_dir(g):   # a linked worktree uses the common hooks
                hooks = os.path.join(g, "hooks")
                if not os.path.isdir(hooks):
                    create_dirs.append(hooks)
                mounts.append(Mount("bind", hooks, hooks, ro=True))
            for name in ("config", "config.worktree"):
                cfg = os.path.join(g, name)
                if os.path.isfile(cfg) and not os.path.islink(cfg):
                    mounts.append(Mount("bind", cfg, cfg, ro=True))
                elif name == "config.worktree" and not os.path.lexists(cfg) and _worktree_config_on(_common_dir(g)):
                    # git reads it once it exists: made empty and covered, or the session could create it
                    create_files.append(cfg)
                    mounts.append(Mount("bind", cfg, cfg, ro=True))
            targets = git_config_targets(g, work_trees)
        for _cfg, key, target in targets:
            if not any(inside(target, gr) for gr in grants) or target in grants or os.path.islink(target):
                continue                     # grantcheck's to report, not ours to cover
            if not os.path.lexists(target):
                (create_dirs if key == "core.hookspath" else create_files).append(target)
            mounts.append(Mount("bind", target, target, ro=True))
    return mounts, create_dirs, create_files


def compose_overlays(grant, skip_rel=(), tree=None):
    tree = tree if tree is not None else Tree()
    out = []
    for dirpath, _dirnames, filenames in _walk(grant, skip_rel, tree):
        links = tree.listing(dirpath)[2]
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            if fn in COMPOSE_FILES and fn not in links and os.path.isfile(full):
                out.append(Mount("bind", full, full, ro=True))
    return out


def plan(*, root, data_ro=(), data_rw=(), compose="rw", mask_skip=(), swap=None, mask=(), code="rw", data_env=False):
    """Build the mount plan. All paths must already be validated real paths; `mask` is the project's own
    mask list, as projectkeys stores it. `code = "ro"` mounts the root read-only: it is then handled exactly
    like a data_ro grant (no git or compose covers in it, the swap read-only, masks over it). `data_env`
    (the project setting is "on") leaves the env files in the ROOT grant unmasked and unswapped: the agent
    sees the real ones. Nothing in the plan changes for `data_bind`: `<root>/data` is part of the root grant,
    and a mask over it is refused when the setting is stored (project.check_trust).

    Every walk here reads one shared Tree, and the plan carries it (`Plan.tree`) so grantcheck.preflight's
    scan walks the same listings instead of reading the grant again (19 Nov 2026)."""
    tree = Tree()
    mounts, dirs, files, notes = [], [], [], []
    ro_root = code == "ro"
    rw_grants = ([] if ro_root else [root]) + list(data_rw)
    data_ro = ([root] if ro_root else []) + list(data_ro)
    if ro_root:
        mounts.append(Mount("bind", root, root, ro=True))      # first: the root, then what lies elsewhere
    for g in rw_grants:
        mounts.append(Mount("bind", g, g))
    for g in data_ro[1 if ro_root else 0:]:
        mounts.append(Mount("bind", g, g, ro=True))
    def skips(g):
        """mask_skip under g, and, for a writable grant, every read-only grant nested in it: walked as part of
        the root, a data_ro grant inside it got the root's dev swap (a writable `.env`, created on the host in
        the read-only grant) and its hooks covers. It keeps its own masks from its own read-only walk
        (decisions.md, 19 Nov; review 21 Nov, #7)."""
        out = _rel_skips(root, g, mask_skip)
        if g in rw_grants:
            out += [os.path.relpath(d, g) for d in data_ro if d != g and inside(d, g)]
        return out

    git_dirs, work_trees = set(), {}
    for g in rw_grants:
        found, outside = find_git_dirs(g, skips(g), tree, work_trees)
        git_dirs |= found
        # a .git file in one grant may point into another grant: protected there; otherwise not mounted
        for checkout, target in outside:
            if not any(inside(target, gr) for gr in rw_grants):
                notes.append(f"{checkout}: .git points to {target}, which is not mounted (git will not work "
                             "there, and its hooks are out of the agent's reach)")
    ro_git_dirs = set()
    for g in data_ro:                            # their configs may name a path in a writable grant
        try:
            ro_git_dirs |= find_git_dirs(g, skips(g), tree, work_trees)[0]
        except AgentboxError as e:               # read-only: it did not refuse the plan before either
            notes.append(f"{e}; a hooks path its repository names in a writable grant is not covered")
    m, d, f = git_overlays(git_dirs, rw_grants, ro_git_dirs, work_trees)
    mounts += m
    dirs += d
    files += f
    if compose == "ro" and not ro_root:          # a read-only cover in a read-only root adds nothing
        mounts += compose_overlays(root, skips(root), tree)
    for g in rw_grants + list(data_ro):          # secret masks apply; only data_env lifts the root's env files
        m, c = secret_mounts(g, ro=g in data_ro, skip_rel=skips(g), swap=swap, notes=notes,
                             real_env=data_env and g == root, tree=tree)
        mounts += m
        files += c
    # The project's own masks come AFTER the secret masks and the swap: one mount per destination and the
    # later entry wins, so a masked path that is also a swap target ends up masked, never substituted.
    for g in rw_grants + list(data_ro):
        m, d = user_masks(g, root=root, mask=mask, skip_rel=skips(g), notes=notes, tree=tree)
        mounts += m
        dirs += d

    mounts += hardlink_masks(mounts, rw_grants + list(data_ro), root, mask_skip, notes, tree)
    # One mount per destination; later (more specific) entries win.
    by_dst = {}
    for m in mounts:
        by_dst[m.dst] = m
    # Nothing is mounted inside a directory mask (audit 6 Oct, N2): a git dir or compose file under
    # secrets/ would otherwise get a real bind on top of the empty cover, showing the real file.
    covers = [d for d, m in by_dst.items() if m.kind == "tmpfs"]
    kept = [m for d, m in by_dst.items() if not any(inside(d, c) and d != c for c in covers)]
    dirs = [d for d in dirs if not any(inside(d, c) and d != c for c in covers)]
    files = [f for f in files if not any(inside(f, c) for c in covers)]
    return Plan(kept, dirs, files, notes, tree)


def remap(p, src_root, dst_root):
    """The same plan with every destination under `src_root` moved under `dst_root`: clone mode walks the
    clone (sources stay host paths in the clone) but the agent sees the owner's path (destinations). Host
    paths to create (`create_dirs`, `create_files`) stay where they are: they are made in the clone."""
    def move(dst):
        return dst_root + dst[len(src_root):] if inside(dst, src_root) else dst
    mounts = [Mount(m.kind, move(m.dst), m.src, m.ro) for m in p.mounts]
    return Plan(mounts, list(p.create_dirs), list(p.create_files), list(p.notes))


def hidden(plan):
    """Paths a session makes UNREADABLE: the secret masks, the directory masks, and the dev-swap targets
    (where the agent sees the substitute, not the real file). A secret at one of these paths cannot be read
    from inside, so grantcheck does not flag it -- this is the only "covered" the scan may use.

    Not the same set as `covered()`. A read-only cover is fully readable; it only stops writes."""
    out = set()
    for m in plan.mounts:
        if m.kind in ("mask", "tmpfs"):
            out.add(os.path.realpath(m.dst))
        elif m.kind == "bind" and os.path.realpath(m.src) != os.path.realpath(m.dst):
            # A dev-swap: the agent sees the stand-in, read-only or not. (This said `not m.ro` from 28 Oct
            # to 11 Nov, meaning to exclude the read-only covers -- but those all bind a path onto itself, so
            # the src/dst test already does, and a swap in a data_ro grant was reported as the secret.)
            out.add(os.path.realpath(m.dst))
    return sorted(out)


def covered(plan, roots):
    """Paths the agent's own container mounts over and a container it SPAWNS would not: `hidden()` plus the
    read-only covers (git hooks/config, compose files). The gate refuses a spawned container's bind that
    reaches any of these, since none of these in-container mounts exist there (crit 5 Oct).

    A read-only bind whose destination is a grant root is not a cover: it is a data_ro grant the agent may
    read, and the gate keeps it read-only in spawned containers (`ro_roots`, audit 5 Oct H3)."""
    real_roots = {os.path.realpath(r) for r in roots}
    out = set(hidden(plan))
    for m in plan.mounts:
        dst = os.path.realpath(m.dst)
        if m.kind == "bind" and m.ro and dst not in real_roots:
            out.add(dst)
    return sorted(out)


def hardlink_masks(mounts, grants, root, mask_skip, notes, tree=None):
    """A cover hides a path, not an inode (audit 6 Oct, N4; spec 4.4): every other name of a covered regular
    file (a mask, a file under a mask dir, the real file behind the .env swap, a read-only cover such as
    .git/config) is masked too. `tree`: the start's shared listings (Tree), or a fresh one."""
    tree = tree if tree is not None else Tree()
    covered_files, cover_dirs = set(), []
    for m in mounts:
        if m.kind == "tmpfs":
            cover_dirs.append(m.dst)
        elif m.kind == "mask" or (m.kind == "bind" and (m.ro or m.src != m.dst) and m.dst not in grants):
            covered_files.add(m.dst)
    for d in cover_dirs:
        for dirpath, _dirnames, filenames in tree.walk(d):
            covered_files.update(os.path.join(dirpath, f) for f in filenames)
    inodes = {}
    for f in covered_files:
        try:
            st = os.lstat(f)
        except OSError as e:
            if e.errno == errno.ENOENT:
                continue                      # gone: it cannot be the target of a live hard link
            raise AgentboxError(f"{f}: cannot stat this covered file ({e}), so another hard link to it "
                                "could not be found and masked")
        if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
            inodes[(st.st_dev, st.st_ino)] = f
    if not inodes:
        return []
    out = []
    for g in grants:
        for dirpath, _dirnames, filenames in _walk(g, _rel_skips(root, g, mask_skip), tree):
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if p in covered_files or any(inside(p, d) for d in cover_dirs):
                    continue
                try:
                    st = os.lstat(p)
                except OSError as e:
                    if e.errno == errno.ENOENT:
                        continue              # vanished mid-walk: not a live hard link
                    raise AgentboxError(f"{p}: cannot stat this file ({e}), so whether it is another hard "
                                        "link to a covered file cannot be told")
                key = (st.st_dev, st.st_ino)
                if st.st_nlink > 1 and key in inodes:
                    out.append(Mount("mask", p))
                    notes.append(f"{p} is another hard link to the covered {inodes[key]}; masked too")
    return out


def mask_skip_paths(root, mask_skip):
    """mask_skip entries as absolute, normalised paths: each is relative to the project root, or absolute.
    The one resolver, for the mask walk here and grantcheck's "(under mask_skip: unmasked)" tag."""
    return [os.path.normpath(s if os.path.isabs(s) else os.path.join(root, s)) for s in mask_skip]


def _rel_skips(root, grant, mask_skip):
    """The mask_skip entries under `grant`, relative to it."""
    return [os.path.relpath(full, grant) for full in mask_skip_paths(root, mask_skip) if inside(full, grant)]


def prepare(p):
    """Create mount points the plan needs on the host (empty hooks dirs, empty .env for the dev swap)."""
    for d in p.create_dirs:
        os.makedirs(d, exist_ok=True)
    for f in p.create_files:
        try:
            write_private(f, "", atomic=False)
        except FileExistsError:
            pass
