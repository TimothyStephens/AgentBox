"""`ab profile` and `ab image`: the host-owned profile, the inbox it feeds, and the personal image layer (the
parser scaffolding is in cli.py)."""
import os
import shlex

from . import adapters, registry
from .cli_common import warn
from .errors import AgentboxError
from .podman import Podman


# --- the host-owned profile and the inbox ------------------------------------------------------------

def _link_in(path):
    """The first symlink, other non-regular entry or `.git` (directory or file) in an inbox item, the item
    itself included, or None.

    An inbox item is agent-written. A copy into the profile follows links, and the profile is loaded by every
    session of every project, so a planted `key -> ~/.ssh/id_ed25519` would be published by `promote`. A
    `.git` would be committed as an embedded repository whose config (`core.fsmonitor`) the host's own git
    then runs on every `git status` of the profile. Walked without following links, as profile._walk does for
    the profile itself."""
    if os.path.basename(path) == ".git" or os.path.islink(path):
        return path
    if os.path.isfile(path):
        return None
    if not os.path.isdir(path):
        return path
    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        for n in sorted(dirnames) + sorted(filenames):
            full = os.path.join(dirpath, n)
            if n == ".git" or os.path.islink(full) or not (os.path.isdir(full) or os.path.isfile(full)):
                return full
    return None


def _refused(path):
    """The AgentboxError for what `_link_in` found (returned, not raised)."""
    from . import profile
    if os.path.basename(path) == ".git":
        return AgentboxError(f"{path} is a git repository inside the item; refusing to promote it (it would be "
                             "committed as an embedded repository, and its config would run on the host)")
    return profile._link_refused(path)


def _inbox_rows(s, agent):
    """Every inbox item of one agent, across all projects, newest first, with its provenance."""
    from . import profile
    reg = registry.load(s.registry_path)
    rows = []
    for project, inbox in profile.all_inboxes(s, agent):
        ledger = profile._read_ledger(inbox)
        for name in profile.items(inbox):
            content = profile.content_id(os.path.join(inbox, name))
            doc = profile.read_sidecar(inbox, name, ledger=ledger, content=content)
            rows.append({"project": project, "name": name, "path": os.path.join(inbox, name),
                         "registered": project in reg, "reviewed": bool(doc.get("reviewed")),
                         "added": doc.get("added", ""), "egress": doc.get("egress", ""),
                         "preset": doc.get("preset", ""), "session": doc.get("session", ""),
                         "unverified": bool(doc.get("unverified")),
                         "content": content,
                         "link": _link_in(os.path.join(inbox, name))})
    return sorted(rows, key=lambda r: (r["added"], r["project"], r["name"]), reverse=True)


def cmd_image_build(s, a):
    """`ab image build <agent>`: build the personal image layer (userimage.build)."""
    from . import userimage
    from .podman import Podman
    userimage.build(s, Podman(s.podman), a.agent, force=a.force)
    return 0


def cmd_profile_harvest(s, a):
    """Read-only: what sessions have put in their inboxes, and nothing else.

    An inbox item is reviewed out of context, often days later, so each line carries where it came from --
    and `egress open` is marked, because an item written by a session that could reach the whole internet
    deserves a closer read before it becomes something every later session loads."""
    from . import profile
    agents = [a.agent] if a.agent else list(adapters.NAMES)
    total, deployed = 0, False
    for agent in agents:
        rows = [r for r in _inbox_rows(s, agent) if a.all or not r["reviewed"]]
        src = s.profile_src(agent)
        print(f"profile {agent}: {src}" + (f"  (commit {profile.commit_id(src)})"
                                           if profile.commit_id(src) else "  (no git repo yet)"))
        if not rows:
            print("  inbox: nothing unreviewed\n")
            continue
        total += len(rows)
        deployed = deployed or bool(_origin(src))
        groups = {}
        for r in rows:
            groups.setdefault((r["name"], r["content"]), []).append(r)
        by_name = {}
        for r in rows:
            by_name.setdefault(r["name"], set()).add(r["content"])
        print(f"  {len(rows)} unreviewed item(s) in {len({r['project'] for r in rows})} project(s):")
        for (name, content), same in sorted(groups.items()):
            where = ", ".join(f"{r['project']}{'' if r['registered'] else ' (project removed)'}"
                              for r in same)
            flags = []
            if any(r["egress"] == "open" for r in same):
                flags.append("FROM AN OPEN-EGRESS SESSION")
            if len(same) > 1:
                flags.append(f"identical in {len(same)} projects")
            if len(by_name.get(name, ())) > 1:
                flags.append("same name, DIFFERENT content elsewhere")
            if any(r["reviewed"] for r in same):
                flags.append("reviewed")
            if any(r["link"] for r in same):
                flags.append("HOLDS A SYMLINK, special file or .git (promote refuses it): "
                             + next(r["link"] for r in same if r["link"]))
            if any(r["unverified"] for r in same):
                flags.append("provenance from the item's own sidecar, which a session can write")
            print(f"    {_shown(name)}  [{content}]  {_shown(where)}")
            print(f"      added {_shown(same[0]['added']) or '?'}  preset {_shown(same[0]['preset']) or '?'}  "
                  f"egress {_shown(same[0]['egress']) or '?'}  session {_shown(same[0]['session']) or '?'}")
            if flags:
                print(f"      ** {_shown('; '.join(flags))}")
            print(_shown(f"      promote: ab profile promote {shlex.quote(same[0]['project'] + '/' + name)} "
                         f"--as {shlex.quote('skills/' + name)}"))
        print()
    if total:
        print("Nothing above is loaded by any session. `promote` copies an item into the profile and commits "
              "it" + (" (into a deployed profile, one with an origin, it copies nothing and prints the steps to "
                      "add it in the profile repository instead)" if deployed else "")
              + "; `dismiss` marks it reviewed and leaves it where it is.")
    return 0


def _shown(text):
    """Agent-written text (an inbox item's name, its sidecar's fields) made safe for a terminal: every
    non-printable character, escape sequences included, is shown as its escape."""
    text = str(text if text is not None else "")
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def _origin(prof):
    """The profile repository's `origin` URL, or "" when it has none (or is not a repository)."""
    from . import profile
    if not os.path.isdir(os.path.join(prof, ".git")):
        return ""
    p = profile._git(prof, "remote", "get-url", "origin", check=False)
    return (p.stdout or "").strip() if p.returncode == 0 else ""


def _find_item(s, agent, spec):
    """The inbox row named by `spec` (`<project>/<item>` or `<item>`). Raises AgentboxError if none or several."""
    rows = [r for r in _inbox_rows(s, agent)
            if spec in (f"{r['project']}/{r['name']}", r["name"])]
    if not rows:
        raise AgentboxError(f"no inbox item {spec!r} for {agent}; `ab profile harvest` lists them")
    if len({(r["project"], r["name"]) for r in rows}) > 1:
        where = ", ".join(f"{r['project']}/{r['name']}" for r in rows)
        raise AgentboxError(f"{spec!r} is ambiguous: {where}. Name it as <project>/<item>.")
    return rows[0]


def cmd_profile_promote(s, a):
    """Copy an inbox item into the host-owned profile and commit it, with where it came from in the message.

    The destination is explicit (`--as`) unless the item is plainly a skill directory: promoting writes into
    the one thing every session loads, in every project, so guessing where it belongs is not good enough."""
    import shutil
    from . import profile
    row = _find_item(s, a.agent, a.item)
    src, prof = row["path"], s.profile_src(a.agent)
    dest = a.as_path
    if not dest:
        if os.path.isdir(src) and os.path.isfile(os.path.join(src, "SKILL.md")):
            dest = f"skills/{row['name']}"
        else:
            raise AgentboxError(f"say where it goes in the profile: --as skills/<name> (one of "
                                f"{', '.join(profile.ITEMS)}). {src} is not plainly a skill directory.")
    if dest.startswith("/") or ".." in dest.split("/"):
        raise AgentboxError(f"--as {dest!r} must be a relative path inside the profile")
    if row["link"]:                   # refused before anything is copied
        raise _refused(row["link"])
    dst = os.path.join(prof, dest)
    origin = _origin(prof)
    if origin:
        # A commit in a deployed clone would make the next `./build.sh deploy` refuse it as diverged.
        q = shlex.quote
        print(f"{prof} is a deployed clone of {origin}; agentbox does not commit there (the next "
              "`./build.sh deploy` would refuse the diverged clone). Promote it in the profile repository:\n")
        print(f"  cd <your clone of {origin}>")
        print(f"  mkdir -p {q(os.path.dirname(dest) or '.')}")
        print(f"  cp -R {q(src)} {q(dest)}")
        print(f"  # check it: no symlinks, nothing you would not want every session to load")
        print(f"  git add -- {q(dest)}")
        what = f"profile: add {dest} (promoted from {row['project']}/{row['name']})"
        print(f"  git commit -m {q(what)}")
        print("  git push")
        print("  ./build.sh deploy")
        print(f"\nThen `ab profile dismiss {q(row['project'] + '/' + row['name'])} --agent {a.agent}` marks the "
              "inbox copy reviewed.")
        return 1
    if os.path.lexists(dst):
        raise AgentboxError(f"{dst} already exists; remove it or choose another --as")
    # The directory first: ensure_repo makes a repository only of a directory that exists.
    os.makedirs(prof, mode=0o700, exist_ok=True)
    profile.ensure_repo(prof, out=print)
    os.makedirs(os.path.dirname(dst) or prof, mode=0o700, exist_ok=True)
    doc = profile.read_sidecar(s.inbox_dir(row["project"], a.agent), row["name"])
    msg = (f"profile: add {dest} (promoted from {row['project']}/{row['name']})\n\n"
           f"project: {row['project']}\nagent: {a.agent}\nsession: {doc.get('session', '?')}\n"
           f"added: {doc.get('added', '?')}\npreset: {doc.get('preset', '?')}\n"
           f"egress: {doc.get('egress', '?')}\n"
           + ("provenance: unverified (from the item's own sidecar, which a session can write)\n"
              if doc.get("unverified") else ""))
    try:
        # Links are copied AS links and the copy checked again: the agent-written item can change after the
        # check above, and following a link planted meanwhile would publish its target.
        if os.path.isdir(src) and not os.path.islink(src):
            shutil.copytree(src, dst, symlinks=True,
                            ignore=shutil.ignore_patterns("*" + profile.SIDECAR, ".git"))
        else:
            shutil.copyfile(src, dst, follow_symlinks=False)
        link = _link_in(dst)
        if link:
            raise _refused(link)
        # Only the promoted path, so nothing else uncommitted in the profile goes in under this item's provenance.
        # Literal, so a `*` or `?` in an agent-chosen name matches only itself.
        spec = ":(literal)" + dest
        profile._git(prof, "add", "--", spec)
        profile._git(prof, "-c", "user.name=agentbox", "-c", "user.email=agentbox@localhost",
                     "commit", "-qm", msg, "--", spec)
    except BaseException:
        # An uncommitted copy would be loaded by every session with no history behind it (the profile reads
        # as dirty). Take it back out, and unstage it, so the profile is as it was.
        if os.path.isdir(dst) and not os.path.islink(dst):
            shutil.rmtree(dst, ignore_errors=True)
        elif os.path.lexists(dst):
            os.unlink(dst)
        profile._git(prof, "reset", "-q", "--", ":(literal)" + dest, check=False)
        raise
    doc.update({"reviewed": True, "promoted_to": dest, "promoted_commit": profile.commit_id(prof)})
    profile.write_sidecar(s.inbox_dir(row["project"], a.agent), row["name"], doc)
    print(f"promoted {row['project']}/{row['name']} -> {dst}")
    print(f"  profile commit {profile.commit_id(prof)}; the next session of every project loads it")
    print(f"  the inbox copy is kept and marked reviewed ({row['path']})")
    return 0


def cmd_profile_install(s, a):
    """`ab profile install <agent>`. The declaration is the profile's; what is installed is agentbox's.

    Not a session: the profile is not a grant, so there is no project, no lock, no scan and no gate --
    just one hardened container behind the same sealed networks and squid a session gets, with the tree
    mounted at the path a session will see it at (installer.py says why that matters)."""
    from . import installer
    if getattr(a, "resolve", False):
        return _profile_resolve(s, a, installer)
    doc = installer.install(s, a.agent, podman=Podman(s.podman), warn=warn, dry_run=a.dry_run)
    if a.dry_run:
        print(f"would install {len(doc['entries'])} entry(ies); the container would run:\n")
        print(doc["script"])
        return 0
    tree = installer.tree_dir(s, a.agent)
    print(f"installed into {tree}")
    print(f"  against {doc['image']['ref']} ({doc['image'].get('cli_version') or 'version unknown'}, "
          f"node {doc['image'].get('node_major') or '?'})")
    for kind in ("npm", "marketplace", "repo"):
        for item in doc["state"].get(kind, []) or []:
            detail = item.get("version") or (item.get("commit") or "")[:12]
            if item.get("plugins"):
                detail += f" ({', '.join(item['plugins'])})"
            print(_shown(f"  {kind:<12} {item.get('name') or item.get('id')} {detail}".rstrip()))
    print(f"  lockfile {os.path.join(tree, installer.LOCKFILE)}")
    print("Sessions mount this read-only. `ab profile install` again after editing plugins.toml.")
    return 0


def _profile_resolve(s, a, installer):
    """`ab profile install <agent> --resolve`: each entry's pin beside what its source has today. Changes
    nothing; the new pins are for the user to paste into the profile repo's plugins.toml. Returns 1 if any
    entry could not be checked."""
    from . import plugins
    path = os.path.join(s.profile_src(a.agent), "plugins.toml")
    if a.dry_run:
        entries = plugins.load(path, plugins.sections_for(a.agent))
        print(f"would ask the sources of {len(entries)} entry(ies); the container would run:\n")
        print(installer.resolve_script(entries))
        return 0
    rows = installer.resolve(s, a.agent, podman=Podman(s.podman), warn=warn)
    width = max(len(r["entry"].label) for r in rows)
    newer = failed = 0
    for r in rows:
        e = r["entry"]
        head = f"  {e.kind:<7} {e.label:<{width}}  "
        if r["error"]:
            failed += 1
            print(head + f"could not tell: {r['error']}")
        elif r["current"] == r["declared"]:
            print(head + f"current ({r['declared']})")
        else:
            newer += 1
            key = "version" if e.kind == "npm" else "ref"
            print(head + f"{r['declared']} -> {r['current']}   ({key} = \"{r['current']}\")")
    print(f"{newer} of {len(rows)} entr{'y has' if newer == 1 else 'ies have'} a newer pin"
          + (f", {failed} could not be checked" if failed else "")
          + ". Git sources are compared with their default branch's HEAD, npm packages with `latest`.")
    if newer:
        origin = _origin(s.profile_src(a.agent))
        if origin:
            print(f"Nothing was changed. To move a pin, edit plugins.toml in the profile repository ({origin}), "
                  f"commit and push, `./build.sh deploy` there, then `ab profile install {a.agent}`. "
                  f"{path} is its deployed copy; an edit there would make the next deploy refuse.")
        else:
            print(f"Nothing was changed. To move a pin, edit {path}, then `ab profile install {a.agent}`.")
    return 1 if failed else 0


def cmd_profile_dismiss(s, a):
    """`ab profile dismiss <item>`: mark an inbox item reviewed and dismissed; nothing is deleted."""
    from . import profile
    row = _find_item(s, a.agent, a.item)
    inbox = s.inbox_dir(row["project"], a.agent)
    doc = profile.read_sidecar(inbox, row["name"])
    doc.update({"reviewed": True, "dismissed": True})
    profile.write_sidecar(inbox, row["name"], doc)
    print(f"dismissed {row['project']}/{row['name']} (kept at {row['path']}; nothing was deleted)")
    return 0


def add_verbs(prof_p, add, ex):
    """The `ab profile` subparsers, built with the CLI's own `add` and `ex` helpers (as screen.add_verbs is)."""
    x = add(prof_p, "harvest", "list what sessions have put in their inboxes, unreviewed first (read-only)",
            ex("ab profile harvest", "ab profile harvest --agent claude --all"))
    x.add_argument("--agent", choices=adapters.NAMES, help="only this agent's profile (default: every agent)")
    x.add_argument("--all", action="store_true", help="include items already reviewed")
    x.set_defaults(fn=cmd_profile_harvest)
    x = add(prof_p, "promote", "copy an inbox item into the profile and commit it, with its provenance in "
                               "the commit message; a deployed profile (one with an origin) is refused and the "
                               "steps to add the item to the profile repo are printed instead",
            ex("ab profile promote web/skills-deploy --as skills/deploy"))
    x.add_argument("item", help="the item, as <project>/<name> (or just <name> when unambiguous)")
    x.add_argument("--agent", default="claude", choices=adapters.NAMES, help="whose profile (default: claude)")
    x.add_argument("--as", dest="as_path", metavar="PATH",
                   help="where it goes inside the profile, e.g. skills/deploy (required unless the item is "
                        "plainly a skill directory)")
    x.set_defaults(fn=cmd_profile_promote)
    x = add(prof_p, "install", "install the plugins the profile declares, in a sandbox, into a tree "
                               "sessions mount read-only",
            ex("ab profile install omp", "ab profile install claude", "ab profile install pi",
               "ab profile install omp --dry-run", "ab profile install omp --resolve"))
    x.add_argument("agent", choices=adapters.NAMES,
                   help="whose plugins.toml to install (for pi: Pi packages, npm and git)")
    x.add_argument("--dry-run", action="store_true",
                   help="print what would be installed and the script that would run; change nothing")
    x.add_argument("--resolve", action="store_true",
                   help="print each entry's pin beside what its source has today (a git source's default "
                        "branch HEAD, an npm package's `latest`), checked in the same sandboxed container; "
                        "install nothing and change nothing. Exit 1 if an entry could not be checked")
    x.set_defaults(fn=cmd_profile_install)
    x = add(prof_p, "dismiss", "mark an inbox item reviewed and leave it where it is (deletes nothing)",
            ex("ab profile dismiss web/notes.md"))
    x.add_argument("item", help="the item, as <project>/<name> (or just <name> when unambiguous)")
    x.add_argument("--agent", default="claude", choices=adapters.NAMES, help="whose profile (default: claude)")
    x.set_defaults(fn=cmd_profile_dismiss)


def add_image_verbs(img_p, add, ex):
    """The `ab image` subparsers, built the same way."""
    x = add(img_p, "build", "build your profile's Containerfile on top of the agent's harness image",
            ex("ab image build claude", "ab image build omp --force"))
    x.add_argument("agent", choices=adapters.NAMES, help="whose harness image to build on")
    x.add_argument("--force", action="store_true",
                   help="rebuild even when an image for this harness and Containerfile already exists")
    x.set_defaults(fn=cmd_image_build)
