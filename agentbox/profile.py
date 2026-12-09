"""The host-owned agent profile: the skills, sub-agents, commands and instructions every session gets.

`~/.config/agentbox/<agent>/profile/` is the source, and only the host writes it. At session start its tree
is hashed, snapshotted to `<data>/profiles/<agent>/<hash>/`, and mounted READ-ONLY at the agent's own load
paths. Four properties follow, and they are the reason for the shape:

  * **Host-owned is trusted.** It loads under every preset, `lockdown` included, where a repo's own
    `.claude`/`.omp` are covered empty. The threat model separates what the user writes on the host from code a
    repository ships, and this is the one channel for the first kind.
  * **A session cannot change what later sessions load.** The load paths are read-only, so a write there
    fails; what a session wants to keep goes to the project's `inbox/`, which is never loaded.
  * **What a session loaded is pinned.** The snapshot is taken at start, so editing the host profile
    mid-session cannot reach a running session, and the hash (with the profile's git commit) goes in the
    session log: "which skills did that session have?" is answerable afterwards.
  * **No symlinks.** A link in the profile would be followed when the snapshot is copied, which is how a
    host secret would end up mounted in a sandbox. Any link refuses the session, by name.

The profile is a git repository (initialised on first use) so promoting an inbox item is a commit with the
item's provenance in the message, and `git log` is the history of what the agent has been taught.
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time

from .errors import AgentboxError
from .fsutil import rmtree, write_private

# What a profile may hold: the paths an agent LOADS. Anything else in the directory is ignored, so a stray
# note or a README cannot become something an agent loads.
ITEMS = ("skills", "agents", "commands", "rules", "prompts", "packages", "CLAUDE.md", "AGENTS.md", "settings.json")
# Hashed and snapshotted as well, though no session mounts them: the inputs to the user's own image layer.
# A change to either has to produce a new profile hash, because `ab image build` reads them.
BUILD_ITEMS = ("plugins.toml", "Containerfile")
SNAPSHOT_ITEMS = ITEMS + BUILD_ITEMS
SIDECAR = ".provenance.json"
SKIP = {".git"}


def _link_refused(path):
    """The AgentboxError for a symlink found in the profile (returned, not raised)."""
    return AgentboxError(f"profile {path} is a symlink; refusing to use it (a link here would be followed "
                         "into the snapshot and mounted into every session)")


def _walk(src):
    """(relpath, absolute path) for the profile files that are hashed and snapshotted, sorted.

    Only `SNAPSHOT_ITEMS`: the rest of the profile repo (README, build.sh, tests) is never loaded, so it must
    not change the hash. Raises AgentboxError on a symlink (the copy would follow it out of the profile) or
    anything that is not a regular file."""
    out = []
    for item in sorted(SNAPSHOT_ITEMS):
        top = os.path.join(src, item)
        if not os.path.lexists(top):
            continue
        if os.path.islink(top):
            raise _link_refused(top)
        if os.path.isfile(top):
            out.append((item, top))
            continue
        if not os.path.isdir(top):
            raise AgentboxError(f"profile {top} is not a regular file or directory; refusing to use it")
        for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP)
            for d in list(dirnames):
                full = os.path.join(dirpath, d)
                if os.path.islink(full):
                    raise _link_refused(full)
            for fn in sorted(filenames):
                full = os.path.join(dirpath, fn)
                if os.path.islink(full):
                    raise _link_refused(full)
                if not os.path.isfile(full):
                    raise AgentboxError(f"profile {full} is not a regular file; refusing to mount it")
                out.append((os.path.relpath(full, src), full))
    return sorted(out)


def tree_hash(src):
    """A stable id for the profile's CONTENT: every file's path, executable bit and bytes, and nothing else.

    No mtimes and no inodes, so re-saving a file with the same bytes keeps the hash and the snapshot is
    reused; `.git` is excluded, so committing does not change it."""
    h = hashlib.sha256()
    files = _walk(src) if os.path.isdir(src) else []
    if not files:
        return ""                            # no profile, or an empty directory: there is nothing to load
    for rel, full in files:
        h.update(rel.encode() + b"\0")
        h.update(b"x" if os.lstat(full).st_mode & 0o111 else b"-")
        with open(full, "rb") as f:
            while True:
                chunk = f.read(1 << 16)
                if not chunk:
                    break
                h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()[:16]


def snapshot(settings, agent, src=None):
    """(snapshot dir, hash) for the agent's profile, copying it only the first time each hash is seen.

    Returns (None, "") when there is no profile. The copy is built beside its destination and renamed into
    place, so a half-copied snapshot is never mounted."""
    src = src or settings.profile_src(agent)
    if not os.path.isdir(src):
        return None, ""
    digest = tree_hash(src)
    if not digest:
        return None, ""                      # the directory exists but holds no files
    base = os.path.join(settings.profiles_dir, agent)
    dst = os.path.join(base, digest)
    if os.path.isdir(dst):
        # The mtime is the "last used" mark `ab session gc` sweeps by.
        try:
            os.utime(dst, None)
        except OSError:
            pass                                 # a sweep that runs too early is the whole cost
        return dst, digest
    os.makedirs(base, mode=0o700, exist_ok=True)
    tmp = os.path.join(base, f".{digest}.{os.getpid()}.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, mode=0o700)
    for rel, full in _walk(src):
        out = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(out), mode=0o700, exist_ok=True)
        shutil.copyfile(full, out, follow_symlinks=False)
        shutil.copymode(full, out, follow_symlinks=False)
    # Named by the hash of what was COPIED: the profile can change between the hash above and the copy.
    digest = tree_hash(tmp)
    dst = os.path.join(base, digest)
    if not digest or os.path.isdir(dst):
        shutil.rmtree(tmp, ignore_errors=True)
        if not digest:
            return None, ""
        return dst, digest
    try:
        os.rename(tmp, dst)
    except OSError:
        shutil.rmtree(tmp, ignore_errors=True)   # another session won the race; its copy is the same bytes
        if not os.path.isdir(dst):
            raise
    return dst, digest


# --- the profile's git history -----------------------------------------------------------------------

def _git(src, *args, check=True):
    """`git -C src <args>`; raises AgentboxError on failure when `check`. core.fsmonitor is off: an embedded
    repository's own config would otherwise run its command on the host at every `git status`."""
    p = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", src, *args], capture_output=True, text=True,
                       timeout=60)
    if check and p.returncode != 0:
        raise AgentboxError(f"git {' '.join(args[:2])} in {src} failed: {(p.stderr or '').strip()[-200:]}")
    return p


def ensure_repo(src, out=None):
    """Make the profile directory a git repository with its contents committed, if it is not one yet. Returns
    True when it did; an existing repo is left exactly as it is."""
    if not os.path.isdir(src):
        return False
    if os.path.isdir(os.path.join(src, ".git")):
        return False
    _git(src, "init", "-q")
    _git(src, "add", "-A")
    if _git(src, "status", "--porcelain").stdout.strip():
        _git(src, "-c", "user.name=agentbox", "-c", "user.email=agentbox@localhost",
             "commit", "-qm", "profile: initial contents")
    if out:
        out(f"ab: made {src} a git repository (the profile's history is what the agent has been taught)")
    return True


def commit_state(src):
    """(commit, dirty) for the profile's git repo: ("", False) without one.

    Recorded beside the content hash: the hash says what a session loaded, the commit which reviewed state
    it came from, and `dirty` that the session loaded something in nobody's history."""
    if not os.path.isdir(os.path.join(src, ".git")):
        return "", False
    p = _git(src, "rev-parse", "--short", "HEAD", check=False)
    if p.returncode != 0:
        return "", bool(_walk(src))          # a repo with no commit yet: everything in it is uncommitted
    return p.stdout.strip(), bool(_git(src, "status", "--porcelain", check=False).stdout.strip())


def commit_id(src):
    """The commit with a `-dirty` suffix, for a one-line display."""
    commit, dirty = commit_state(src)
    return commit + ("-dirty" if commit and dirty else "")


# --- the inbox ---------------------------------------------------------------------------------------

def items(path):
    """The inbox's top-level entries (a skill directory, a note), sidecars excluded."""
    if not os.path.isdir(path):
        return []
    return sorted(n for n in os.listdir(path) if not n.endswith(SIDECAR))


def sidecar_path(inbox, name):
    """Path of an inbox item's provenance sidecar."""
    return os.path.join(inbox, name + SIDECAR)


# Sessions can write sidecars, so a sidecar is a claim; the host's record lives in a ledger no session mounts.
# See docs/decisions.md, "30 Nov 2026: promote leaves a deployed profile alone; inbox review state lives on
# the host (review 30 Nov, #1, #2, #14, #15)".

def ledger_path(inbox):
    """The host-only ledger for an inbox at `<project dir>/<agent>/inbox`."""
    agent_dir = os.path.dirname(os.path.abspath(inbox))
    return os.path.join(os.path.dirname(agent_dir), f"inbox-{os.path.basename(agent_dir)}.json")


def _read_ledger(inbox, strict=False):
    """The inbox's ledger as a dict; {} when missing. A ledger that is unreadable, not JSON, not an object or a
    symlink is also {} unless `strict`, which raises AgentboxError instead, so a write never replaces a damaged
    ledger (and every review record in it) with one entry."""
    path = ledger_path(inbox)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as f:
            doc = json.load(f)
        if isinstance(doc, dict):
            return doc
        err = "not a JSON object"
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        err = str(e)
    if strict:
        raise AgentboxError(f"the inbox ledger {path} is damaged ({err}); it holds the host's review records, so "
                            "it is not overwritten. Repair or move it aside, then retry.")
    return {}


# What a session-written sidecar may claim; anything else in it is dropped, and the file itself is opened only
# when it is a regular file (a planted symlink would otherwise copy its target into the ledger and the inbox).
CLAIM_KEYS = ("project", "agent", "session", "preset", "egress", "added")


def _read_claim(path):
    """The provenance keys (`CLAIM_KEYS`, string values only) of a session-written sidecar; {} when it is
    missing, not a regular file, a symlink, unreadable or not a JSON object."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return {}
    try:
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return {}
            doc = json.loads(f.read(1 << 16))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    return {k: doc[k] for k in CLAIM_KEYS if isinstance(doc.get(k), str)}


def read_sidecar(inbox, name, ledger=None, content=None):
    """An item's provenance and review state, as the HOST recorded them.

    From the ledger when it has the item; otherwise from the item's own sidecar (`CLAIM_KEYS` only), marked
    `unverified` and never reviewed (a session can write a sidecar saying anything). A ledger record made from
    such claims keeps `unverified`. `reviewed` holds only while the item's content is what was reviewed: an
    item rewritten after review is unreviewed again. `ledger` (the parsed ledger) and `content` (the item's
    `content_id`) save a caller that already has them a second read."""
    entry = (_read_ledger(inbox) if ledger is None else ledger).get(name)
    if isinstance(entry, dict):
        doc = dict(entry)
    else:
        doc = _read_claim(sidecar_path(inbox, name))
        doc = {**doc, "unverified": bool(doc)}
    seen = doc.get("reviewed_content")
    item = os.path.join(inbox, name)
    doc["reviewed"] = bool(seen) and os.path.lexists(item) and \
        seen == (content_id(item) if content is None else content)
    return doc


def write_sidecar(inbox, name, doc):
    """Record an item's provenance and review state in the host ledger (and its sidecar, for people). With
    `reviewed` true, the item's current content is what is recorded as reviewed; `unverified` true is kept.
    Raises AgentboxError when the ledger is damaged (it is never overwritten then)."""
    write_sidecars(inbox, {name: doc})


def write_sidecars(inbox, docs):
    """`write_sidecar` for several items ({name: doc}) in one ledger write, under the ledger's lock."""
    import fcntl
    out = {}
    for name, doc in docs.items():
        doc = dict(doc)
        if not doc.get("unverified"):
            doc.pop("unverified", None)
        if doc.get("reviewed"):
            doc["reviewed_content"] = content_id(os.path.join(inbox, name))
        else:
            doc.pop("reviewed_content", None)
        out[name] = doc
    lock = ledger_path(inbox) + ".lock"
    fd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        # A dismiss and a teardown can write the same ledger at once; each read-modify-write is whole.
        fcntl.flock(fd, fcntl.LOCK_EX)
        ledger = _read_ledger(inbox, strict=True)
        ledger.update(out)
        write_private(ledger_path(inbox), json.dumps(ledger, indent=1, sort_keys=True))
    finally:
        os.close(fd)
    for name, doc in out.items():
        side = sidecar_path(inbox, name)
        if os.path.islink(side) or (os.path.lexists(side) and not os.path.isfile(side)):
            if os.path.isdir(side) and not os.path.islink(side):
                rmtree(side)
            else:
                os.unlink(side)
        if os.path.isdir(inbox):
            write_private(side, json.dumps(doc, indent=1, sort_keys=True))


def record_new_items(settings, project, agent, before, *, session, preset, egress, now=None):
    """Give every inbox item this session added (not in `before`) a provenance record, and return their names.

    Called at teardown, the only moment the host knows which items are new. A sidecar the session wrote
    itself for a new item is overwritten; only the ledger's own earlier record for the same session is kept
    (not one made from a sidecar's unverified claims)."""
    inbox = settings.inbox_dir(project, agent)
    new = [n for n in items(inbox) if n not in set(before or ())]
    ledger = _read_ledger(inbox)
    added = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now or time.time()))
    docs = {}
    for name in new:
        existing = ledger.get(name)
        if isinstance(existing, dict) and existing.get("added") and existing.get("session") == session \
                and not existing.get("unverified"):
            continue                        # a second teardown of the same session: keep the first record
        docs[name] = {"project": project, "agent": agent, "session": session, "preset": preset,
                      "egress": egress, "added": added, "reviewed": False}
    if docs:
        write_sidecars(inbox, docs)
    return new


def all_inboxes(settings, agent):
    """[(project, inbox dir)] for every project that has one, registered or not: an item outliving the
    project that made it is exactly what `ab profile harvest` must still show."""
    out = []
    for project in settings.projects_on_disk():
        inbox = settings.inbox_dir(project, agent)
        if os.path.isdir(inbox) and items(inbox):
            out.append((project, inbox))
    return out


def _hash_file(h, path):
    """Feed the file at `path` into hash `h`, in chunks."""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 16)
            if not chunk:
                break
            h.update(chunk)


def content_id(path):
    """A hash of an inbox item's content, so two sessions that produced the same skill group together, and a
    review is tied to the content it saw. Read in chunks (an inbox item can be large); links are not followed,
    but a link's target text counts, so retargeting one changes the id."""
    h = hashlib.sha256()
    if os.path.islink(path):
        h.update(b"L" + os.readlink(path).encode())
        return h.hexdigest()[:12]
    if os.path.isfile(path):
        _hash_file(h, path)
        return h.hexdigest()[:12]
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = sorted(dirnames)
        for fn in sorted(filenames + [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]):
            full = os.path.join(dirpath, fn)
            h.update(os.path.relpath(full, path).encode() + b"\0")
            if os.path.islink(full):
                h.update(b"L" + os.readlink(full).encode() + b"\0")
            elif os.path.isfile(full):
                _hash_file(h, full)
                h.update(b"\0")
    return h.hexdigest()[:12]


# --- what a session mounts ---------------------------------------------------------------------------

class Loaded:
    """One session's profile: the snapshot it mounts, and the identity of what it loaded."""

    def __init__(self, agent, src, dir=None, hash="", commit="", dirty=False, mounts=(), notes=(),
                 off_reason=""):
        self.agent, self.src, self.dir, self.hash, self.commit = agent, src, dir, hash, commit
        self.dirty = dirty                          # the profile tree differs from its own last commit
        self.mounts = list(mounts)                  # (host src, container dst, read_only)
        self.covers = []                            # the dsts among `mounts` that are empty covers
        self.notes = list(notes)
        self.off_reason = off_reason                # "flag" | "project" when the profile is not loaded

    @property
    def names(self):
        """The basenames of the load paths the profile supplies (empty covers excluded)."""
        return [os.path.basename(dst) for _src, dst, _ro in self.mounts if dst not in self.covers]

    @property
    def off(self):
        return bool(self.off_reason)

    def log_line(self):
        """The session-log line recording what was loaded (or why nothing was)."""
        if self.off:
            return f"profile {self.agent}=off reason={self.off_reason}\n"
        return (f"profile agent={self.agent} hash={self.hash or '(none)'} commit={self.commit or '(no repo)'} "
                f"dirty={'yes' if self.dirty else 'no'} snapshot={self.dir or '(none)'} "
                f"loaded={','.join(self.names) or '(nothing)'}\n")

    @property
    def display(self):
        """A short description for people: the hash and commit, or why the profile is off."""
        if self.off:
            return f"off ({self.off_reason})"
        return (f"{self.hash or '(none)'}"
                + (f" (commit {self.commit}{', uncommitted changes' if self.dirty else ''})"
                   if self.commit else " (not committed)" if self.hash else ""))


# The agents that had a seed before the host-owned profile existed (Claude, OMP). Pi came after, and its
# ~/.config/agentbox/pi/settings.json is Pi's settings seed, read every session (adapters/pi.py).
LEGACY_SEED_AGENTS = ("claude", "omp")


def migrate_legacy_seed(settings, agent, out=None):
    """Move a pre-profile seed (`~/.config/agentbox/<agent>/settings.json`, `CLAUDE.md`, `commands/`) down
    into `profile/`, once, and say so.

    Moved, not read in place, so there is one location. Nothing is overwritten: an item already in the
    profile wins and the old one is left, with a message through `out`. Returns the names moved."""
    if agent not in LEGACY_SEED_AGENTS:
        return []                    # Pi's seed dir holds its live settings.json, never a pre-profile seed
    base = os.path.join(settings.config_dir, agent)
    profile_dir = settings.profile_src(agent)
    if not os.path.isdir(base):
        return []
    moved, kept = [], []
    for item in ITEMS:
        src = os.path.join(base, item)
        if not os.path.lexists(src):
            continue
        dst = os.path.join(profile_dir, item)
        if os.path.lexists(dst):
            kept.append(item)
            continue
        os.makedirs(profile_dir, mode=0o700, exist_ok=True)
        shutil.move(src, dst)
        moved.append(item)
    if moved and out:
        out(f"ab: moved {', '.join(moved)} from {base} into {profile_dir} -- the host-owned profile every "
            f"session now loads read-only. Nothing reads the old location any more.")
    if kept and out:
        out(f"ab: {', '.join(kept)} exist in BOTH {base} and {profile_dir}; the profile's copy is what "
            f"sessions load. Delete the ones in {base} once you have checked them.")
    return moved


# --- the user's own image layer ----------------------------------------------------------------------
# `agentbox-base -> agentbox-<agent> -> this`. A user layer is profile content like a skill is, so
# `--no-profile` never selects one (session.Session._resolve_image).
USER_IMAGE_REPO = "localhost/agentbox-{agent}-user"
CONTAINERFILE = "Containerfile"
CONTRACT = ("a user Containerfile must begin with `ARG BASE`, then `FROM ${BASE}`, and may hold no other "
            "FROM: `ab image build` passes the current harness image as BASE, and a layer that names its "
            "own base is not a layer on this harness")


def containerfile(src):
    """The profile's Containerfile as bytes, or None when it has none -- which is the normal case, and
    means "no user image layer", not an error."""
    p = os.path.join(src, CONTAINERFILE)
    if os.path.islink(p) or not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        return f.read()


def user_image_key(harness_id, recipe):
    """The tag a user layer built on THIS harness image from THIS recipe carries.

    Keyed on the harness image ID and the Containerfile, deliberately NOT on the profile hash: adding a
    skill must not invalidate a built image, and a new harness image must. The build context adds nothing:
    `ab image build` passes an empty one (and `check_user_containerfile` refuses a COPY/ADD from it). See docs/decisions.md, "4 November 2026 -- the
    personal image layer, and why it is keyed on the harness image ID"."""
    h = hashlib.sha256()
    h.update(harness_id.encode() + b"\0" + recipe)
    return h.hexdigest()[:16]


def user_image_ref(agent, harness_id, recipe):
    """The full image reference of the user layer for this agent, harness image and recipe."""
    return f"{USER_IMAGE_REPO.format(agent=agent)}:{user_image_key(harness_id, recipe)}"


_HEREDOC = re.compile(r"<<(-?)([\"']?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _directives(recipe):
    """(KEYWORD, rest) for each Containerfile instruction, continuations joined (blank lines inside one
    ignored), comments and heredoc bodies (`COPY <<EOF /dst` ... `EOF`) dropped."""
    out, buf = [], ""
    lines = iter(recipe.decode("utf-8", errors="replace").splitlines())

    def emit(text):
        word, _, rest = text.strip().partition(" ")
        out.append((word.upper(), rest.strip()))
        # The body lines are file content, not instructions; skip to each heredoc's terminator in turn.
        for dash, _q, term in _HEREDOC.findall(text):
            for body in lines:
                if (body.lstrip("\t") if dash else body) == term:
                    break

    for raw in lines:
        if raw.lstrip().startswith("#") or (buf and not raw.strip()):
            continue                         # a blank line inside a continuation does not end it
        stripped = raw.rstrip()
        if stripped.endswith("\\"):
            buf += stripped[:-1] + " "
            continue
        buf += stripped
        if buf.strip():
            emit(buf)
        buf = ""
    if buf.strip():
        emit(buf)
    return out


def check_user_containerfile(recipe):
    """Raise AgentboxError unless the recipe follows CONTRACT and copies nothing from the build context.
    Returns the directives when it does."""
    ds = _directives(recipe)
    froms = [i for i, (word, _rest) in enumerate(ds) if word == "FROM"]
    if len(froms) != 1:
        raise AgentboxError(f"{CONTAINERFILE}: expected exactly one FROM, found {len(froms)}; {CONTRACT}")
    i = froms[0]
    base = ds[i][1].split()[0] if ds[i][1] else ""
    if base not in ("${BASE}", "$BASE"):
        raise AgentboxError(f"{CONTAINERFILE}: FROM {base or '(nothing)'} is not allowed; {CONTRACT}")
    before = ds[:i]
    if [w for w, _r in before if w != "ARG"]:
        raise AgentboxError(f"{CONTAINERFILE}: only `ARG BASE` may come before the FROM; {CONTRACT}")
    if not any(w == "ARG" and r.split("=")[0].strip() == "BASE" for w, r in before):
        raise AgentboxError(f"{CONTAINERFILE}: `ARG BASE` must be declared above the FROM that uses it, "
                            f"or ${{BASE}} is empty; {CONTRACT}")
    for word, rest in ds[i + 1:]:
        if word in ("COPY", "ADD") and _local_sources(word, rest):
            raise AgentboxError(f"{CONTAINERFILE}: `{word} {rest[:60]}` copies from the build context. The "
                                "context is the whole profile, and the built layer is reused as long as the "
                                "harness and this file are unchanged (`user_image_key`), so an edit to a "
                                "copied file would never reach the image. Put the content in the file "
                                "(`COPY <<EOF`), fetch it with `ADD --checksum=... <url>`, or install it in a RUN")
    return ds


def _local_sources(word, rest):
    """The build-context sources of a COPY/ADD line ([] for a heredoc, a `--from=` copy, or ADD of URLs)."""
    parts = rest.split()
    flags = [p for p in parts if p.startswith("--")]
    args = [p for p in parts if not p.startswith("--")]
    if word == "COPY" and any(f.startswith("--from=") for f in flags):
        return []
    if args and args[0].startswith("["):
        try:
            args = json.loads(rest[rest.index("["):])
        except ValueError:
            return [rest]
    srcs = [a for a in args[:-1] if not a.startswith("<<")]
    if word == "ADD":
        srcs = [a for a in srcs if not a.startswith(("https://", "http://", "git@"))]
    return srcs


def load_for_session(settings, adapter, *, out=None, off_reason=""):
    """Snapshot the agent's profile and work out what to mount read-only where.

    `adapter.profile_mounts` maps a profile load DIRECTORY to the container path the agent loads it from; one
    the profile does not have (or has empty) gets an empty read-only cover there instead (`empty_cover`).
    `adapter.profile_copies` (files the agent writes itself) are handled by `copy_into_state` instead.

    With `off_reason` set (`ab session start --no-profile`, or `profile = "off"` on the project) nothing is
    read or changed at all: no snapshot, no repo, no legacy-seed migration. Returns a `Loaded`."""
    if off_reason:
        return Loaded(adapter.name, settings.profile_src(adapter.name), off_reason=off_reason)
    src = settings.profile_src(adapter.name)
    migrate_legacy_seed(settings, adapter.name, out=out)
    ensure_repo(src, out=out)
    dir, digest = snapshot(settings, adapter.name)
    commit, dirty = commit_state(src)
    loaded = Loaded(adapter.name, src, dir=dir, hash=digest, commit=commit, dirty=dirty)
    for item, dst in sorted((adapter.profile_mounts or {}).items()):
        path = os.path.join(dir, item) if dir else ""
        if path and os.path.exists(path):
            loaded.mounts.append((path, dst, True))
        else:
            # Unmounted, the agent would load this path from its writable state, where a session could plant
            # items for later ones. See docs/decisions.md, "30 Nov 2026: every profile load path is covered;
            # agent-dir prompt files are moved aside (review 30 Nov, #4, #5, #6, #13)".
            loaded.mounts.append((empty_cover(settings, adapter.name), dst, True))
            loaded.covers.append(dst)
    return loaded


def empty_cover(settings, agent):
    """`<data>/profiles/<agent>/.empty`: an empty directory only the host writes, bind-mounted read-only over
    each profile load directory the profile does not supply. Made afresh when anything is in it or it is not a
    plain directory (gc sweeps only hash-named snapshots, so it is never removed under a session)."""
    path = os.path.join(settings.profiles_dir, agent, ".empty")
    if os.path.islink(path) or (os.path.lexists(path) and not os.path.isdir(path)):
        os.unlink(path)
    elif os.path.isdir(path) and os.listdir(path):
        shutil.rmtree(path)
    os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def copy_into_state(settings, adapter, state_dir):
    """Copy the profile items that cannot be mounted read-only (`adapter.profile_copies`, e.g. Claude Code's
    settings.json, which it writes itself) into the per-project state dir, replacing what is there. Called at
    every start, so a session's edits do not survive. Returns the items copied."""
    src = settings.profile_src(adapter.name)
    copied = []
    for item in adapter.profile_copies or ():
        s, d = os.path.join(src, item), os.path.join(state_dir, item)
        if os.path.islink(s) or not os.path.isfile(s):
            continue
        if os.path.islink(d) or (os.path.lexists(d) and not os.path.isfile(d)):
            # The state dir is the agent's: a link or directory a session left here is dropped, not followed.
            if os.path.isdir(d) and not os.path.islink(d):
                rmtree(d)
            else:
                os.unlink(d)
        shutil.copyfile(s, d)
        copied.append(item)
    return copied
