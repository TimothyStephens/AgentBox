"""`plugins.toml`: what `ab profile install <agent>` installs, and the rules every entry has to satisfy.

The schema is the profile repo's, not agentbox's. Three entry kinds:

  * `[[plugin]]` -- a **marketplace** plugin: `id`, `marketplace`, `source`, `ref`. The source repo carries
    `.omp-plugin/marketplace.json`, or `.claude-plugin/marketplace.json` as the Claude-compatible fallback.
  * `[[npm]]` -- an **npm package** at an exact `version`.
  * `[[repo]]` -- a **git checkout**, `extension_dir` being the subdirectory that holds the extension (`.` when
    the repo is it).

Every `ref` is a 40-character sha and every npm version exact; what those pull in transitively is not pinned
(the installer records it instead). Every string becomes argv or a directory name in an install container
with network, so anything doubtful, including an unknown key, is refused with AgentboxError. See
docs/decisions.md, "5 November 2026 (later) -- `plugins.toml` is the profile's format, and agentbox was wrong
about it" and "30 Nov 2026: plugin installs record their resolved packages, check catalog sources, and run no
Bun scripts (review 30 Nov, launcher #10, #11, #12)".
"""
import os
import re
import tomllib

from .errors import AgentboxError

# OMP's own naming rule for a plugin name and a marketplace name: ASCII letters, digits, hyphens and dots,
# starting and ending with a letter or digit (reference/omp/marketplace.md, "Naming rules").
OMP_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?$")
OMP_NAME_MAX = 64
OMP_ID_MAX = 128
# A pinned commit. Nothing else: not a branch, not a tag, not an abbreviated sha.
SHA40 = re.compile(r"^[0-9a-f]{40}$")
# GitHub shorthand, as `/marketplace add` takes it.
SHORTHAND = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
# An npm package name: `pkg` or `@scope/pkg`.
NPM_NAME = re.compile(r"^(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$")
# An exact version: 1.2.3 with an optional prerelease/build. No ranges, no tags.
NPM_VERSION = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?$")
# A directory name in the installed tree.
PLAIN_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

KEYS = {"plugin": {"id", "marketplace", "source", "ref"},
        "npm": {"name", "version"},
        "repo": {"name", "url", "ref", "extension_dir"}}
REQUIRED = {"plugin": KEYS["plugin"], "npm": KEYS["npm"], "repo": {"name", "url", "ref"}}
SECTIONS = ("plugin", "npm", "repo")
# Which sections each agent's plugins.toml may use; a section the agent cannot honour is refused by name.
# For Pi, a `[[repo]]`'s `extension_dir` is the Pi package's directory inside the repo.
AGENT_SECTIONS = {"omp": SECTIONS, "claude": ("plugin",), "pi": ("npm", "repo")}
# `[[repo]]` names and `[[plugin]]` marketplaces share `<tree>/.agentbox/sources/`; `_check_unique` checks them.


class Entry:
    """One thing to install. `kind` is "plugin", "npm" or "repo"; `label` is what names it in a message."""

    def __init__(self, kind, label, **fields):
        self.kind = kind
        self.label = label
        self.__dict__.update(fields)

    def __repr__(self):
        return f"Entry({self.kind}, {self.label})"

    def __eq__(self, other):
        return isinstance(other, Entry) and self.__dict__ == other.__dict__


def _refuse(what, why):
    raise AgentboxError(f"plugins.toml: {what}: {why}")


def _str(table, key, what):
    v = table.get(key)
    if not isinstance(v, str) or not v.strip():
        _refuse(what, f"{key} must be a non-empty string")
    return v


def _check_keys(table, kind, what):
    """Unknown keys are refused rather than ignored: a typo'd key that is quietly dropped leaves an entry
    missing the very thing this file exists to state."""
    extra = sorted(set(table) - KEYS[kind])
    if extra:
        _refuse(what, f"unknown key(s) {', '.join(extra)} (allowed: {', '.join(sorted(KEYS[kind]))})")
    missing = sorted(REQUIRED[kind] - set(table))
    if missing:
        _refuse(what, f"missing {', '.join(missing)}")


def _check_sha(ref, what):
    if not SHA40.match(ref):
        _refuse(what, f"ref {ref!r} is not a 40-character commit sha. A branch or tag is not a pin: "
                      "marketplace catalogs are mutable, and an unpinned install is not reproducible")


def _check_https(url, what, key="url"):
    if not url.startswith("https://"):
        _refuse(what, f"{key} {url!r} must be https:// (git://, http:// and ssh remotes are refused: no "
                      "unauthenticated transport, and an ssh remote would need a key in the container)")
    host = url[len("https://"):].split("/", 1)[0]
    if "@" in host:
        _refuse(what, f"{key} {url!r} carries credentials; a credential never enters a sandbox")
    if not host or host.startswith(".") or ".." in url:
        _refuse(what, f"{key} {url!r} is not a plain https URL")


def _check_omp_name(name, what, field):
    if not OMP_NAME.match(name) or len(name) > OMP_NAME_MAX:
        _refuse(what, f"{field} {name!r} is not an OMP name: ASCII letters, digits, hyphens and dots, "
                      f"starting and ending with a letter or digit, at most {OMP_NAME_MAX} characters")


def sections_for(agent):
    """The sections an agent's plugins.toml may use; every section for an agent this module does not know,
    so the per-agent rule can only narrow what is accepted, never widen it."""
    return AGENT_SECTIONS.get(agent, SECTIONS)


def parse(text, sections=SECTIONS):
    """[Entry] in file order, every rule checked. Raises AgentboxError on anything doubtful; returns [] for
    an empty file, because an agent with no plugins declared is a normal state and not an error.

    `sections` narrows which kinds are allowed (`sections_for(agent)`): a section the file format knows but
    this agent cannot use is refused with a message saying so, which is a different thing from a typo."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise AgentboxError(f"plugins.toml: not valid TOML ({e})")
    unknown = sorted(set(doc) - set(SECTIONS))
    if unknown:
        _refuse("file", f"unknown section(s) {', '.join(unknown)} "
                        f"(expected {', '.join('[[%s]]' % s for s in SECTIONS)})")
    not_here = sorted(set(doc) & (set(SECTIONS) - set(sections)))
    if not_here:
        _refuse("file", f"section(s) {', '.join('[[%s]]' % s for s in not_here)} cannot be used by this "
                        f"agent (it takes {', '.join('[[%s]]' % s for s in sections)} only)")
    out = []
    for kind in sections:
        tables = doc.get(kind, [])
        if not isinstance(tables, list):
            _refuse(f"[{kind}]", f"must be written as [[{kind}]], one table per entry")
        for i, table in enumerate(tables):
            if not isinstance(table, dict):
                _refuse(f"[[{kind}]] #{i + 1}", "is not a table")
            out.append(_entry(kind, table, f"[[{kind}]] #{i + 1}"))
    _check_unique(out)
    return out


def _plugin(table, what):
    pid = _str(table, "id", what)
    marketplace = _str(table, "marketplace", what)
    source = _str(table, "source", what)
    ref = _str(table, "ref", what)
    if len(pid) > OMP_ID_MAX:
        _refuse(what, f"id {pid!r} is longer than {OMP_ID_MAX} characters")
    name, sep, after = pid.partition("@")
    if not sep:
        _refuse(what, f"id {pid!r} must be written as <name>@<marketplace>")
    if after != marketplace:
        _refuse(what, f"id {pid!r} ends in @{after} but marketplace is {marketplace!r}: that is one name "
                      "said twice, and a mismatch installs something other than what is declared")
    _check_omp_name(name, what, "the plugin name in id")
    _check_omp_name(marketplace, what, "marketplace")
    # A marketplace source is GitHub shorthand or a URL, and `/marketplace add` takes either. A local path
    # is refused: the install runs in a container with none of the host's filesystem in it.
    if not SHORTHAND.match(source):
        _check_https(source, what, key="source")
    _check_sha(ref, what)
    return Entry("plugin", pid, id=pid, marketplace=marketplace, source=source, ref=ref)


def _npm(table, what):
    name = _str(table, "name", what)
    version = _str(table, "version", what)
    if not NPM_NAME.match(name):
        _refuse(what, f"name {name!r} is not an npm package name")
    if not NPM_VERSION.match(version):
        _refuse(what, f"version {version!r} is not an exact version. A range or a tag resolves to "
                      "different code on different days; name the version you tested")
    return Entry("npm", name, name=name, version=version)


def _repo(table, what):
    name = _str(table, "name", what)
    url = _str(table, "url", what)
    ref = _str(table, "ref", what)
    ext = table.get("extension_dir", ".")
    if not isinstance(ext, str) or not ext.strip():
        _refuse(what, "extension_dir must be a non-empty string")
    if not PLAIN_NAME.match(name):
        _refuse(what, f"name {name!r} becomes a directory in the installed tree: letters, digits, '.', '_' "
                      "and '-'")
    _check_https(url, what)
    _check_sha(ref, what)
    # Joined onto the clone, so it must stay inside it. `normpath(rel) == rel` rejects `a/../..`, `a//b`
    # and `a/..` in one rule; the two explicit cases are an absolute path and a leading `..`.
    if ext.startswith("/") or ext.split("/")[0] == ".." or os.path.normpath(ext) != ext:
        _refuse(what, f"extension_dir {ext!r} must be a plain relative path inside the repo")
    return Entry("repo", name, name=name, url=url, ref=ref, extension_dir=ext)


def _entry(kind, table, what):
    _check_keys(table, kind, what)
    return {"plugin": _plugin, "npm": _npm, "repo": _repo}[kind](table, what)


def _check_unique(entries):
    """Refuse a label listed twice, one marketplace at two sources or refs, and a `[[repo]]` named like a
    `[[plugin]]`'s marketplace (both would be cloned to `.agentbox/sources/<name>`)."""
    seen = set()
    dirs = {}
    catalogs = {}
    for e in entries:
        if (e.kind, e.label) in seen:
            _refuse(f"{e.kind} {e.label}", "is listed twice")
        seen.add((e.kind, e.label))
        if e.kind == "plugin":
            # Two plugins from one catalog share one clone, so one source at one commit.
            first = catalogs.setdefault(e.marketplace, e)
            if (first.source, first.ref) != (e.source, e.ref):
                _refuse(f"plugin {e.label}", f"marketplace {e.marketplace!r} is declared at two different "
                                             f"refs or sources ({first.source}@{first.ref[:12]} for {first.label}, "
                                             f"{e.source}@{e.ref[:12]}); one catalog has one source and commit")
        name = e.marketplace if e.kind == "plugin" else e.name if e.kind == "repo" else None
        if name is None:
            continue
        if name in dirs and dirs[name] != e.kind:
            _refuse(f"{e.kind} {e.label}", f"{'name' if e.kind == 'repo' else 'marketplace'} {name!r} is also the "
                                           f"{'marketplace' if e.kind == 'repo' else 'name'} of a "
                                           f"[[{dirs[name]}]] entry; both would be cloned to "
                                           f".agentbox/sources/{name}")
        dirs.setdefault(name, e.kind)


def load(path, sections=SECTIONS):
    """[Entry] for a profile's plugins.toml; [] when there is none. A symlink is refused, as everywhere
    else in the profile: it would be followed out of the profile and into the installed tree."""
    if os.path.islink(path):
        raise AgentboxError(f"{path} is a symlink; refusing to read it")
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except FileNotFoundError:
        return []
    except OSError as e:
        raise AgentboxError(f"cannot read {path}: {e}")
    try:
        text = raw.decode()
    except UnicodeDecodeError:
        raise AgentboxError(f"{path} is not UTF-8 text")
    return parse(text, sections)


def npm_args(entries):
    """`name@version` for each npm entry, in file order."""
    return [f"{e.name}@{e.version}" for e in entries if e.kind == "npm"]


def summary(entries):
    """What `ab profile install` and the session log report: counts by kind, in a fixed order."""
    counts = [(kind, len([e for e in entries if e.kind == kind])) for kind in SECTIONS]
    said = ", ".join(f"{n} {kind}" + ("s" if n != 1 else "") for kind, n in counts if n)
    return said or "nothing declared"
