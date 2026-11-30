"""Track 1 (Tim, 6 Oct): the grant is for code; secrets and live data live outside it. This is the primary
rule — the masks and the gate's cover checks are defence in depth behind it.

Before a session starts, each grant root is scanned for things that should not be in a grant the agent gets
read-write:
  * a non-empty file with a masked name (`mounts.MASK_FILES`: `.env`, `.env.*`, `*.env`, `.netrc`, `.pgpass`,
    `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`), or any file under a `secrets/` directory, that the masks do
    not cover (an un-masked secret the agent could read);
  * a `.git` whose remote URLs carry credentials (`https://user:pass@host`), or whose config names a
    `core.hooksPath` or `include.path` the session's read-only covers cannot reach (outside every grant, a
    symlink, or in a config that cannot be read): the owner's git would run or read what the agent writes;
  * files that look like live data: `*.db` / `*.sqlite` / `*.sqlite3` / `*.duckdb` / `*.sql` / `*.dump` over
    LIVE_DATA_MB, and any host path a compose file in the grant binds as a volume holding such data.

If any are found, the session refuses to start and names them. `ab project add --i-understand-grant-exposure`,
or `ab project accept-grant-exposure <name>`, records an acknowledgement per project (like history secrets);
the ack is over each finding's content, so a change to the file's content (not only its path) re-prompts.

This is a safety net under the design's threat model (mistake containment, not a wall against a malicious
agent); it catches the common shapes, not every one. Scanning covers what it can read: a directory owned by
another user (a rootless container's data dir) can't be read and is reported as a warning, not descended into.
Known limitations (secrets under other names, more data shapes) are in `docs/decisions.md`.
"""
import hashlib
import os
import re
import stat

from . import mounts
from .errors import AgentboxError
from .fsutil import inside

LIVE_DATA_MB = 1
SECRET_FILES = mounts.MASK_FILES          # one list: the scan looks for exactly what the masks would hide (item 28)
DATA_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".duckdb", ".sql", ".dump")
CRED_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")     # scheme://user:password@host
WALK_SKIP = set(mounts.WALK_SKIP) - {".git"}                            # .git is scanned for credential URLs


def _is_secret_name(fn, in_secrets):
    return in_secrets or mounts._masked(fn)


def _git_credential_urls(git_dir):
    for name in ("config", "config.worktree"):
        p = os.path.join(git_dir, name)
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        if CRED_URL.search(text):
            yield p


def _git_config_escapes(git_dir, grants, work_trees=None):
    """Config paths of one git dir that the session's covers do not reach (mounts.git_overlays covers the
    rest): a hooksPath or include outside every grant, one that is a symlink (the agent could retarget it),
    a config file that is itself a symlink, or a config git cannot read. Each is (text, sig). `work_trees`:
    find_git_dirs' {git dir: checkout}, so a relative hooksPath resolves as the plan resolves it."""
    for name in ("config", "config.worktree"):
        cfg = os.path.join(git_dir, name)
        if os.path.islink(cfg):
            # Review 21 Nov, #5: the read-only cover binds a regular config only (a bind would follow the link
            # to wherever it points, and the agent could retarget it), and git_config_targets does not read
            # one, so a symlinked config was neither covered, nor read, nor reported. The sig is the real
            # file: a read-only repo's config linked into a writable grant refuses like any other escape.
            real = os.path.realpath(cfg)
            yield (f"git config file is a symlink, so it is neither covered read-only nor checked: {cfg} -> "
                   f"{real}; replace the link with the file itself"), f"gitcfg:{real}"
    try:
        targets = mounts.git_config_targets(git_dir, work_trees)
    except AgentboxError as e:
        yield f"git config cannot be read, so its hooks path is not covered: {e}", f"gitcfg:{git_dir}"
        return
    for cfg, key, target in targets:
        if os.path.islink(target):
            yield (f"git config {key} is a symlink, which the read-only cover would not pin: {target} "
                   f"(set in {cfg})"), f"gitcfg:{target}"
        elif not any(inside(target, g) for g in grants):
            yield (f"git config {key} points outside the grant, so it is not covered read-only: {target} "
                   f"(set in {cfg}); the host's git runs or reads what a session writes there"), f"gitcfg:{target}"
        elif any(os.path.realpath(target) == os.path.realpath(g) for g in grants):
            # Covering it read-only would make the whole grant read-only, so mounts.git_overlays leaves it
            # writable: the owner's git would run hooks the session wrote at the grant's top level (review
            # 16 Nov, R-2).
            yield (f"git config {key} points at a grant's root, which cannot be covered read-only without "
                   f"covering the whole grant: {target} (set in {cfg}); point it at a subdirectory such as "
                   f".githooks"), f"gitcfg:{target}"


def _compose_data_binds(path, grant):
    """Host paths a compose file binds as volumes (short `./x:/y` or long `source:`), resolved under the
    compose file's directory, that exist and are inside the grant. A best-effort text scan: no YAML parse,
    since a bind here is a finding regardless of the rest of the file."""
    base = os.path.dirname(path)
    out = set()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        s = line.strip().lstrip("-").strip().strip('"').strip("'")
        src = None
        if s.startswith(("./", "../", "/", "~")) and ":" in s:
            src = s.split(":", 1)[0]
        elif s.startswith("source:"):
            src = s[len("source:"):].strip().strip('"').strip("'")
        if not src or src.startswith("$"):
            continue
        real = os.path.realpath(os.path.join(base, os.path.expanduser(src)))
        if os.path.exists(real) and inside(real, grant) and _looks_like_data(real):
            out.add(real)
    return out


def _looks_like_data(path):
    """A compose-bound path that is, or contains, a data file (so a code bind like ./app is not flagged)."""
    if os.path.isfile(path):
        return path.lower().endswith(DATA_SUFFIXES)
    for _dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in WALK_SKIP]
        if any(f.lower().endswith(DATA_SUFFIXES) for f in filenames):
            return True
    return False


def _sig(path, st):
    """A content signature for a file finding: path plus size, mtime and inode, so the ack re-prompts when the
    file's content changes, not only when its path does (audit 6 Oct, M4)."""
    return f"{path}|{st.st_size}|{st.st_mtime_ns}|{st.st_ino}"


def _under_mask_skip(root, path, mask_skip):
    return any(inside(path, full) for full in mounts.mask_skip_paths(root, mask_skip))


# Findings a READ-ONLY grant still refuses (a read-only project root, code = ro): reading is enough to leak them.
READABLE_REFUSED = ("unmasked secret file", "git credentials")


def scan(root, grants, mask_skip=(), covered=(), warn_grants=(), readable_grants=(), env_ok=(), data_ok=(), tree=None):
    """Return (findings, warnings). Each finding is {"text": <shown>, "sig": <for the fingerprint>}; a grant
    with any finding refuses to start until acknowledged. Warnings are shown but do not block (audit 6 Oct,
    the cheap half of H1: entries the scanner can't read or that another user owns). `mask_skip` is NOT
    honoured here (H3): it is a speed knob for the mask walk, not an exemption; a secret under it is unmasked,
    so it must still be reported. `covered` are paths the masks hide (an empty cover makes a secret safe).

    `warn_grants` are the read-only data grants. They are scanned exactly the same way, but their findings
    come back as warnings (F4): a read-only grant holding live data is the declared purpose of the
    `analysis-offline` and `operate` presets, so it is reported, never refused. Before this they were not
    scanned at all, so what was in them was invisible. One exception: a repo in a read-only grant whose config
    names a hooks path or include in a WRITABLE grant that the covers cannot pin (a symlink, a grant root) is a
    finding, since the owner's git in that repo would run what the session wrote.

    The two trusted opt-outs (decisions.md, 19 Nov 2026): an env file (`mounts.env_file`) under a path in
    `env_ok` (the root, when `data_env` is on) is shown to the agent on purpose, so it is not an "unmasked
    secret"; live data and compose data binds under a path in `data_ok` (`<root>/data`, when `data_bind` is
    on) are the agent's on purpose, so they are not findings. Data grants are never in either list.

    `tree` is the mount plan's `mounts.Tree` (preflight passes it), so the scan walks the listings the plan
    read rather than reading every directory again; without one, a fresh Tree reads them here."""
    tree = tree if tree is not None else mounts.Tree()
    covered = {os.path.realpath(c) for c in covered}
    env_ok = [os.path.realpath(e) for e in env_ok]
    data_ok = [os.path.realpath(d) for d in data_ok]
    # The data grants: their env files stay masked under data_env (mounts.plan), so they stay findings, even
    # in a data grant that lies inside the root.
    excluded = {os.path.realpath(g) for g in list(grants) + list(warn_grants) + list(readable_grants)
                if os.path.realpath(g) != os.path.realpath(root)}

    def env_trusted(p, fn, in_secrets):
        return (not in_secrets and mounts.env_file(fn) and any(inside(p, e) for e in env_ok)
                and not any(inside(p, x) for x in excluded))

    def data_trusted(p):
        return any(inside(os.path.realpath(p), d) for d in data_ok)

    uid = os.getuid()
    limit = LIVE_DATA_MB << 20

    # is_covered(p) is `any(inside(p, c) for c in covered)`, answered with set lookups instead of a pass over
    # the cover list per call (a pass per directory and per secret-named file was 3M `inside` calls on a
    # 22k-directory grant, 19 Nov): `inside(p, c)` is `p == c` or `p` starting with `c.rstrip("/") + "/"`,
    # i.e. c (less a trailing "/") is p cut just before one of its "/" characters.
    cover_prefixes = {c.rstrip("/") for c in covered}

    def is_covered(p):
        if p in covered:
            return True
        i = p.find("/")
        while i != -1:
            if p[:i] in cover_prefixes:
                return True
            i = p.find("/", i + 1)
        return False

    found, ro_found, warn = {}, {}, set()
    all_grants = [os.path.realpath(g) for g in list(grants) + list(warn_grants) + list(readable_grants)]
    rw_grants = [os.path.realpath(g) for g in grants]
    blocking = found
    readable = {}           # findings in a read-only project root (code = ro), sorted out after the walk

    def onerror(e):
        warn.add(f"{getattr(e, 'filename', '?')}: unreadable ({getattr(e, 'strerror', e)}); a container's data "
                 "dir? move it out of the grant")

    def walk(grant, found):
        # A subdirectory the walk reaches is not a symlink and has none below the grant, so its realpath is
        # the grant's realpath plus the rest; when the grant is already real (plan's paths are), that is the
        # path itself, and the realpath (an lstat per component) the cover test used to make is not needed.
        real = (lambda p: p) if os.path.realpath(grant) == grant else os.path.realpath
        for dirpath, dirnames, filenames in tree.walk(grant, onerror=onerror):
            rel = os.path.relpath(dirpath, grant)
            links = tree.listing(dirpath)[2]
            has_git = ".git" in dirnames             # os.path.isdir(.git) can only be true for a listed dir
            kept = []
            for d in dirnames:
                if d in WALK_SKIP or d in links:
                    continue
                full = os.path.join(dirpath, d)
                if is_covered(real(full)):
                    continue
                try:
                    st = os.lstat(full)
                except OSError as e:
                    onerror(e)
                    continue
                if st.st_uid != uid:
                    warn.add(f"{full}: owned by uid {st.st_uid}, not you; a container's data "
                             "dir? move it out of the grant")
                    continue                             # not descended: the scanner can't see inside it anyway
                kept.append(d)
            dirnames[:] = kept
            gd = os.path.join(dirpath, ".git")
            if has_git and os.path.isdir(gd):
                for c in _git_credential_urls(gd):
                    found[f"git credentials in a remote URL: {c}"] = f"gitcred:{c}"
            in_secrets = any(part in mounts.MASK_DIRS for part in rel.split(os.sep))
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                try:
                    st = os.lstat(p)
                except OSError as e:
                    onerror(e)
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                if st.st_uid != uid and not os.access(p, os.R_OK):
                    warn.add(f"{p}: owned by uid {st.st_uid}, not you (unreadable); a container's data file?")
                    continue
                if (_is_secret_name(fn, in_secrets) and st.st_size and not is_covered(p)
                        and not env_trusted(p, fn, in_secrets)):
                    tag = " (under mask_skip: unmasked)" if _under_mask_skip(root, p, mask_skip) else ""
                    found[f"unmasked secret file{tag}: {p}"] = _sig(p, st)
                if (fn.lower().endswith(DATA_SUFFIXES) and st.st_size >= limit and not is_covered(p)
                        and not data_trusted(p)):
                    found[f"live data ({st.st_size >> 20} MB): {p}"] = _sig(p, st)
            for fn in filenames:
                if fn in mounts.COMPOSE_FILES and fn not in links:
                    cf = os.path.join(dirpath, fn)
                    for b in _compose_data_binds(cf, grant):
                        if not is_covered(b) and not data_trusted(b):
                            try:
                                sig = _sig(b, os.lstat(b))
                            except OSError:
                                sig = f"compose:{b}"
                            found[f"compose data bind: {b} (bound by {cf})"] = sig

    # The config escape check runs over every git dir the plan's covers consider (mounts.find_git_dirs): bare
    # repos, separate git dirs and `.git/modules/*` too, which git_overlays leaves to this scan. Only `<dir>/.git`
    # was checked here before (review 21 Nov, #6). find_git_dirs reads the same Tree, so no directory is listed
    # twice. Each git dir is checked by the grant it lies in.
    work_trees = {}
    git_dirs = {}
    unreadable = {}
    for g in all_grants:
        # An unreadable `.git` file is a finding of its own, and the walk goes on: one used to turn the whole
        # grant's escape check into a warning (review 23 Nov, #12). mounts.plan refuses a writable grant first.
        errs = []
        git_dirs[g] = mounts.find_git_dirs(g, tree=tree, work_trees=work_trees, errors=errs)[0]
        unreadable[g] = errs

    def config_escapes(grant, found):
        real_grant = os.path.realpath(grant)
        for path, text in unreadable.get(real_grant, ()):
            # it may name a git dir whose config names a writable path: refused wherever a writable grant exists
            (blocking if found is blocking or rw_grants else found)[text] = f"gitfile:{path}"
        for gd in sorted(git_dirs.get(real_grant, ())):
            if not inside(gd, real_grant):
                continue
            for text, sig in _git_config_escapes(gd, all_grants, work_trees):
                if (found is ro_found or found is readable) and rw_grants and (
                        sig == f"gitcfg:{gd}" or any(inside(sig_path(sig), g) for g in rw_grants)):
                    # a read-only repo naming an uncoverable path in a WRITABLE grant: the owner's git in that
                    # repo runs what the session writes there, so this refuses like any escape (read-only root
                    # proposal, section 3). A config it cannot read may name one, so it refuses too (decision
                    # 19 Nov 2026; mounts.plan refuses it first).
                    blocking[f"{text} (a repository in a read-only grant: {gd})"] = sig
                else:
                    found[text] = sig

    for grant in grants:
        walk(grant, found)
        config_escapes(grant, found)
    for grant in warn_grants:
        walk(grant, ro_found)
        config_escapes(grant, ro_found)
    for text in ro_found:
        warn.add(f"in a read-only data grant (allowed, since read-only, but worth knowing): {text}")
    for grant in readable_grants:
        walk(grant, readable)
        config_escapes(grant, readable)
    for text, sig in readable.items():
        if text.startswith(READABLE_REFUSED):
            found[text] = sig            # readable is enough to leak it
        else:
            warn.add(f"in the read-only project root (it cannot be changed from the session): {text}")
    return [{"text": t, "sig": g} for t, g in sorted(found.items())], sorted(warn)


def preflight(settings, name, entry, *, plan=None, code=None):
    """The one grant scan (audit F-6). `ab session start`, `ab project check` and add/set validation all come here, so
    the verdict `check` prints is the verdict `run` reaches. Returns (findings, warnings, fingerprint); the
    fingerprint is "" when there is nothing to accept.

    `plan` is the session's already-built mount plan, passed by `ab session start` so there is no second plan and no
    chance of divergence. Without one, the plan is built from the registry entry exactly as a session would
    build it: `compose` is an effective setting (a preset can set it), while `mask_skip` and `swap` are the
    project's own (see projectkeys.KEYS).
    """
    from . import presets
    if plan is None or code is None:
        eff = presets.effective(name, dict(entry, name=name), presets.load_presets(settings.presets_dir))
        code = eff["code"][0] if code is None else code
    data_env, data_bind = entry.get("data_env") == "on", entry.get("data_bind") == "on"
    if plan is None:
        plan = mounts.plan(root=entry["root"], data_ro=entry.get("data_ro", []),
                           data_rw=entry.get("data_rw", []), compose=eff["compose"][0],
                           mask_skip=entry.get("mask_skip", []),
                           swap=mounts.effective_swap(entry.get("swap")), mask=entry.get("mask", []), code=code,
                           data_env=data_env)
    # A read-only root (code = ro) is scanned as a READABLE grant: what can leave through the model API (an
    # unmasked secret, a credential in a git remote) still refuses; what could only be damaged by a write
    # (live data, compose data binds, git config escapes) is reported as a warning.
    ro_root = code == "ro"
    # The scan walks the listings the plan read (mounts.Tree): one read of each directory per start. Taken off
    # the plan here, so a session that keeps its plan does not keep the listings, and nothing later walks a
    # stale snapshot.
    tree, plan.tree = plan.tree, None
    findings, warnings = scan(entry["root"], ([] if ro_root else [entry["root"]]) + list(entry.get("data_rw", [])),
                              entry.get("mask_skip", []), covered=mounts.hidden(plan),
                              warn_grants=entry.get("data_ro", []),
                              readable_grants=[entry["root"]] if ro_root else [],
                              env_ok=[entry["root"]] if data_env else [],
                              data_ok=[mounts.data_dir(entry["root"])] if data_bind else [], tree=tree)
    return findings, warnings, (fingerprint(findings) if findings else "")


def fingerprint(findings):
    """A stable id for a set of findings, over each finding's content signature, so the ack re-prompts when a
    finding's content changes, not just its path (audit 6 Oct, M4). Accepts finding dicts or plain strings."""
    sigs = [(f["sig"] if isinstance(f, dict) else f) for f in findings]
    return hashlib.sha256("\n".join(sorted(sigs)).encode()).hexdigest()[:16]


def sig_path(sig):
    """The path a finding's signature is about. Signatures are `<path>|size|mtime|inode`, or `gitcred:<path>`
    / `compose:<path>` / `gitcfg:<path>` where there is no file to stat."""
    sig = str(sig)
    for prefix in ("gitcred:", "compose:", "gitcfg:"):
        if sig.startswith(prefix):
            return sig[len(prefix):]
    return sig.split("|", 1)[0]


def accepted_sigs(value):
    """The finding signatures a stored acknowledgement covers. An acknowledgement written before they were
    recorded holds only the fingerprint (a bare string), so there is nothing to compare finding by finding:
    () means "not known", not "nothing was accepted" — check `acceptance_fingerprint` for that."""
    return tuple(str(s) for s in value) if isinstance(value, list) else ()


def acceptance_fingerprint(value):
    """The short id for a stored acknowledgement, whichever shape it is in. This is what `ab project show`
    prints and what `ab project check` compares, so the display is unchanged by the stored shape."""
    if isinstance(value, list):
        return fingerprint(value) if value else ""
    return str(value or "")


def matches(value, findings):
    """Does a stored acknowledgement describe exactly these findings?"""
    return acceptance_fingerprint(value) == (fingerprint(findings) if findings else "")


def compare(value, findings):
    """(new, gone, changed) between what was accepted and what the scan finds now -- `new` and `changed` as
    finding texts, `gone` as paths (the text of a finding that no longer exists is not recorded). None when
    the acknowledgement holds only a fingerprint, so no comparison is possible."""
    sigs = set(accepted_sigs(value))
    if not sigs:
        return None
    by_path = {}
    for s in sigs:
        by_path.setdefault(sig_path(s), set()).add(s)
    new, changed, seen = [], [], set()
    for f in findings:
        sig = f["sig"] if isinstance(f, dict) else f
        text = f["text"] if isinstance(f, dict) else f
        seen.add(sig_path(sig))
        if sig in sigs:
            continue
        (changed if sig_path(sig) in by_path else new).append(text)
    gone = sorted(p for p in by_path if p not in seen)
    return new, gone, changed


def _diff_lines(value, findings):
    if not value:
        return [f"  not accepted: {f['text'] if isinstance(f, dict) else f}" for f in findings]
    diff = compare(value, findings)
    if diff is None:
        return ["  (the stored acknowledgement records only a fingerprint, so which findings changed cannot "
                "be shown; the next acceptance records them)"]
    new, gone, changed = diff
    lines = []
    for label, items in (("new since the acceptance", new), ("changed since the acceptance", changed)):
        for t in items:
            lines.append(f"  {label}: {t}")
    for p in gone:
        lines.append(f"  no longer in the grant: {p}")
    return lines or ["  (the same findings, in a different order)"]


def change_message(name, findings, accepted, loosenings):
    lines = [f"project {name}: the grant exposure has changed since it was accepted, and this edit grants "
             f"something new, so it is refused."]
    lines += _diff_lines(accepted, findings)
    lines.append("  this edit would also grant: " + "; ".join(loosenings))
    lines.append(f"Accept the new state with `ab project accept-grant-exposure {name}` (or pass "
                 f"--i-understand-grant-exposure here), or move the findings out of the grant. "
                 f"`ab project check {name}` lists everything in it.")
    return "\n".join(lines)


def unblocked_message(name, findings, accepted):
    """The edit grants nothing new, so it is not blocked -- but the exposure is still there and a session
    will still refuse (audit F-5)."""
    lines = [f"ab: project {name}: the grant exposure does not match what was accepted:"]
    lines += _diff_lines(accepted, findings)
    lines.append(f"  this edit grants nothing new, so it proceeds. A SESSION WILL REFUSE to start until the "
                 f"findings are moved out of the grant or accepted with `ab project accept-grant-exposure "
                 f"{name}`.")
    return "\n".join(lines)


def acceptance_message(name, findings, accepted):
    lines = [f"ab: project {name}: accepted {len(findings)} grant finding(s):"]
    lines += [f"  - {f['text'] if isinstance(f, dict) else f}" for f in findings]
    if accepted:
        lines.append("  newly accepted by this command:")
        lines += _diff_lines(accepted, findings)
    lines.append("  move secrets and live data out of the grant when you can.")
    return "\n".join(lines)


def message(name, findings):
    lines = [f"project {name}: the grant holds secrets or live data the agent would get read-write. A grant is "
             "for code; move these out of the grant (for a secret file, a masked name — .env, *.env, .netrc, "
             "*.pem, *.key, *.p12, or a secrets/ directory — also covers it). Found:"]
    lines += [f"  - {f['text'] if isinstance(f, dict) else f}" for f in findings]
    lines.append(f"To run anyway, recording that you accept this exposure: "
                 f"`ab project accept-grant-exposure {name}` (or `--i-understand-grant-exposure` at add time).")
    return "\n".join(lines)
