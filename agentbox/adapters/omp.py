"""OMP (oh-my-pi) adapter.

Nothing a session loads comes from the host's ~/.omp: that directory is not read at all (5-6 Nov; the
setting that named it is retired, config.RETIRED). `~/.omp` in a session is a tmpfs of the session user,
with these mounted on top:

  * **the installed plugin tree**, `~/.config/agentbox/omp/plugins`, which `ab profile install omp` builds
    from the profile's `plugins.toml` in one hardened container against the image's own OMP (installer.py).
    Mounted READ-ONLY at `~/.omp/plugins`, with the tree's copy of `marketplaces.json` beside it at
    `~/.omp/marketplaces.json` (`plugin_mounts`). The tree's lockfile names the image it was built against,
    and the session says so when that no longer matches or `plugins.toml` has changed since (`plugin_notes`).
    `--no-profile` and `profile = "off"` mount none; lockdown mounts the tree but runs OMP with
    `--no-extensions`, so nothing in it loads (decisions.md, 15 Oct).
  * **the two user files** Tim creates himself under `~/.config/agentbox/omp/` (USER_FILES): `config.yml`,
    mounted read-only at `~/.omp/agentbox-config.yml` and named in `PI_CONFIG_FILES` as an overlay OMP ranks
    above its own `agent/config.yml`; and `mcp.json`, mounted read-only at `agent/.mcp.json`. Neither is
    copied from ~/.omp, parsed or cleaned; a missing one is said out loud once per start.
  * **the host-owned profile** -- skills, rules, prompts, sub-agents, commands -- read-only at OMP's own
    load paths under `agent/` (PROFILE_DIRS; profile.py; a directory the profile lacks is covered empty and
    read-only), and the inbox read-write at `agent/inbox`. Prompt files OMP loads from `agent/` (SYSTEM.md
    and the like, LOADED_AT_START) are moved to the inbox before every start.

Per project and persistent, read-write: ~/.omp/agent (sessions, OMP's databases) and ~/.omp/logs, from
~/.local/share/agentbox/projects/<project>/omp/, with the code-loading places under `agent/` covered empty
and read-only (CODE_DIRS, CODE_FILES). Generated per session, read-only: agent/models.yml (only providers
with a key file, plus the local model server) and agent/AGENTS.md. The rest of ~/.omp (run/, caches) is the
session's tmpfs home.
"""
import ipaddress
import json
import os
import re
from urllib.parse import urlsplit

from .. import keys as keysmod
from .. import miniyaml
from ..config import HOME
from ..errors import AgentboxError
from ..fsutil import write_private
from . import Adapter, SessionSetup

C_OMP = os.path.join(HOME, ".omp")                     # ~/.omp inside the session
# The installed plugin tree and the marketplace registry beside it, at the paths OMP decides. A session
# mounts them READ-ONLY from `~/.config/agentbox/omp/plugins`, which `ab profile install omp` builds.
# These are the only two things a session gets for plugins, and nothing at all comes from the host's
# ~/.omp any more (5 Nov; installer.py and decisions.md say what that replaced and why).
TREE_DST = os.path.join(C_OMP, "plugins")
MARKETPLACES_DST = os.path.join(C_OMP, "marketplaces.json")
# Files Tim creates himself under ~/.config/agentbox/omp/ (never copied from ~/.omp, never parsed or cleaned:
# he is responsible for what is in them), mounted read-only at OMP's own path when they exist.
#
# `config.yml` joined them on 4 Nov. It used to come from `~/.omp/agent/config.yml` -- the host OMP's OWN
# config -- so changing the default model of the OMP Tim runs himself changed the default model of every
# agentbox session with it. agentbox's copy is now the only one a session sees.
#
# Since 12 Nov it is NOT mounted over `agent/config.yml`: OMP saves its settings by write-and-rename, and a
# rename onto a bind mount fails with EBUSY, which killed the first interactive session that saved anything.
# It is mounted read-only at CONFIG_OVERLAY and named in PI_CONFIG_FILES, an overlay OMP ranks ABOVE its own
# `agent/config.yml` (reference/omp/settings.md, "Precedence"), so the host's values still win over anything a
# session writes, and `agent/config.yml` is ordinary per-project agent state OMP may write. An explicit
# `--config` (the lockdown overlay) ranks above PI_CONFIG_FILES, so lockdown wins over the host file too.
USER_FILES = (("config.yml", "agentbox-config.yml"),
              ("mcp.json", "agent/.mcp.json"))
# `mags-codedev.yaml` is no longer a user file (15 Nov): MAGS-CodeDev f48ef34 dropped the ~/.omp/agent path
# and reads ~/.config/mags-codedev/config.yaml only; a file mounted at the old path was simply ignored.
CONFIG_OVERLAY = f"{C_OMP}/agentbox-config.yml"
# agentbox's own privacy settings, always mounted and named FIRST in PI_CONFIG_FILES (20 Nov). OMP 18.13.3's
# default web search chain starts with Parallel's keyless public endpoint, which is sent the query, the
# session id and the model name, then Exa, Firecrawl and public scrapers; its fetch tool can fall back to
# r.jina.ai. This pins search to the session model's own (`web/hosted`, no fallbacks: a model without search
# gets none) and fetch to the in-process reader. OMP lets a later overlay win key by key, so Tim's config.yml
# can still change one of these deliberately; the session's own agent/config.yml ranks below both and cannot.
# pi-lens (a plugin in both the OMP and Pi profiles) installs linters and language servers at runtime, and
# refreshes them: archives are checked against pinned sha256s, but its npm, pip, pipx and gem installs take
# whatever is latest. Off in every OMP and Pi session (20 Nov); it uses the tools the image has.
PI_LENS_NO_INSTALL = {"PI_LENS_DISABLE_TOOL_INSTALL": "1", "PI_LENS_DISABLE_LSP_INSTALL": "1",
                      "PI_LENS_DISABLE_TOOL_REFRESH": "1"}
PRIVACY_OVERLAY = f"{C_OMP}/agentbox-privacy.yml"
PRIVACY_SETTINGS = ("modelRoles:\n  web: web/hosted\n"
                    "retry:\n  fallbackChains:\n    web: []\n"
                    "providers:\n  fetch: native\n")
CONFIG_FILES_ENV = "PI_CONFIG_FILES"
# Places in the per-project agent dir OMP loads code or code-running config from. They are covered read-only
# (empty) so one session cannot plant something every later session of the project runs (review 2026-10-01
# #2). The prompt dirs (skills, rules, prompts, agents, commands) are the profile's read-only mounts, or an empty
# read-only cover where the profile has none (PROFILE_DIRS; review 30 Nov, #4); autolearn writes only to
# AUTOLEARN_DIR.
CODE_DIRS = ("agent/extensions", "agent/hooks", "agent/tools")
# Autolearn's own output directory. OMP writes learned skills ONLY here; `agent/skills` holds authored
# skills and autolearn never writes to it, and both are discovered unconditionally
# (oh-my-pi: packages/coding-agent/src/autolearn/managed-skills.ts, discovery/builtin.ts, docs/skills.md).
# That is what makes a read-only profile at agent/skills safe: see docs/decisions.md, 29 Oct.
AUTOLEARN_DIR = "agent/managed-skills"
# The profile's load paths: host-owned skills, rules, prompts, sub-agents and commands, read-only. Authored
# content, which is exactly what the profile is -- so `agent/skills` is the right home for it.
PROFILE_DIRS = ("skills", "rules", "prompts", "agents", "commands")
CODE_FILES = ("agent/.mcp.json", "agent/mcp.json", "agent/settings.json")
SECRET_HEADER = re.compile(r"auth|key|token|secret|cookie|session", re.I)
LOCAL_PROVIDER = "llama-cpp"
LOCKDOWN_OVERLAY = f"{C_OMP}/agentbox-lockdown.yml"
# Code and config a repo can ship for OMP (or that OMP reads from Claude's layout). In lockdown each one that
# exists is covered, empty and read-only: --no-extensions does not stop custom tools (itest, 1 Oct). The
# project's .omp is covered whole rather than by a hand-picked list of its loaders (review step 5C, L1); Claude's
# settings files are where its hooks are declared.
REPO_CODE = (".omp", ".claude/extensions", ".claude/hooks", ".claude/tools", ".claude/settings.json",
             ".claude/settings.local.json", ".mcp.json")
LOCKDOWN_SETTINGS = "mcp:\n  enableProjectConfig: false\n"
PATH = f"{C_OMP}/bin:/root/.bun/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def plugin_mounts(settings, warn, plugins=True):
    """[(host src, container dst)] for the installed plugin tree, read-only. [] when there is nothing to
    mount, which is a normal state and not an error.

    **This replaced a whitelist.** Plugins used to come from the host's `~/.omp`, which only
    `omp-env install` produced, and most of `adapters/omp.py` existed because that directory was one
    agentbox did not control: the provisioned-link validation, the `versions/<v>` resolution, the
    referenced-version scan, the credential hard-link check and a mid-start recheck in case an
    `omp-env install` moved something underneath a starting session. agentbox owns this tree, builds it
    itself, and replaces it whole, so none of that is needed: a session mounts two paths read-only.

    `plugins=False` (`ab session start --no-profile`, or `profile = "off"`) returns nothing. agentbox's own
    `config.yml` still arrives either way -- the flag turns off the profile and its plugins, not
    agentbox's configuration of the agent."""
    from .. import installer           # local: installer imports session, which imports this package
    if not plugins:
        return []
    tree = installer.tree_dir(settings, "omp")
    if os.path.islink(tree):
        raise AgentboxError(f"{tree} is a symlink; refusing to mount it")
    if not os.path.isdir(tree):
        warn(f"agentbox: no plugins installed ({tree} does not exist); OMP runs on its own built-ins. "
             "`ab profile install omp` installs what the profile's plugins.toml declares")
        return []
    out = [(tree, TREE_DST)]
    mk = os.path.join(tree, installer.MARKETPLACES_COPY)
    if os.path.islink(mk):
        raise AgentboxError(f"{mk} is a symlink; refusing to mount it")
    if os.path.isfile(mk):
        out.append((mk, MARKETPLACES_DST))
    else:
        warn(f"agentbox: the installed tree has no {installer.MARKETPLACES_COPY}, so marketplace plugins "
             f"will not load; `ab profile install omp` writes it")
    return out


def plugin_notes(settings, warn, image_labels, plugins=True):
    """Say what the tree is, and whether it still fits this image. Silent when there are no plugins."""
    from .. import installer, plugins as plugindecl
    if not plugins:
        return
    try:
        declared = plugindecl.load(os.path.join(settings.profile_src("omp"), "plugins.toml"))
    except AgentboxError as e:
        warn(f"agentbox: {e}")       # a broken plugins.toml must not stop a session from starting
        declared = None
    if not os.path.isdir(installer.tree_dir(settings, "omp")):
        return                        # plugin_mounts already said so
    for line in installer.staleness(settings, "omp", image_labels, declared=declared):
        warn(f"agentbox: {line}")


def _walk_strings(obj):
    if isinstance(obj, dict):
        for v in obj.values():
            yield from _walk_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_strings(v)
    elif isinstance(obj, str):
        yield obj


def _host_of(url, where):
    """(host, port) of a provider's baseUrl. The URL itself goes into the mounted models.yml verbatim, so
    anything in it besides scheme, host, port and path is refused: `user:pass@` is a credential in a
    sandbox (`.hostname` would have dropped it from the check and kept it in the file), and a query or
    fragment is where an `?api_key=` would hide."""
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        raise AgentboxError(f"{where}: bad baseUrl {url!r}")
    if parts.scheme not in ("http", "https") or not host:
        raise AgentboxError(f"{where}: baseUrl {url!r} must be http(s)://host/...")
    if parts.username is not None or parts.password is not None:
        raise AgentboxError(f"{where}: baseUrl {url!r} carries credentials; keys live only in "
                            "~/.config/agentbox/keys/ (`ab keys set`), never in the models file")
    if parts.query or parts.fragment:
        raise AgentboxError(f"{where}: baseUrl {url!r} has a query or fragment; a base URL is "
                            "scheme://host[:port]/path only")
    return host, port or (443 if parts.scheme == "https" else 80)


def _ip(host):
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def profile_instructions(settings, agent, profile_on):
    """The profile's own AGENTS.md, to follow the sandbox notes in the generated AGENTS.md ("" when the profile is
    off, or has none), as Claude's CLAUDE.md is the notes and then the profile's CLAUDE.md (19 Nov: OMP and Pi
    wrote the notes alone, so the profile's shared rules reached neither). A symlink is not followed."""
    if not profile_on:
        return ""
    path = os.path.join(settings.profile_src(agent), "AGENTS.md")
    if os.path.islink(path) or not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    return "\n" + text.lstrip() if text.strip() else ""


def build_models(seed, *, keys, model_host, model_port, warn, label="OMP"):
    """The session's models.yml from the keyless seed.

    Returns (doc, domains, used_keys): providers are kept only when their key file exists, except the local
    model server, which is always there when `model_host` is set (agentbox.toml; no committed default). Each kept key is referenced by its variable name (AB_KEY_<NAME>);
    its API domains are returned for the proxy's model allowlist.
    """
    seed = seed or {}
    if not isinstance(seed, dict) or not isinstance(seed.get("providers", {}), dict):
        raise AgentboxError(f"{label} model seed: expected a top-level `providers:` mapping")
    doc = {k: v for k, v in seed.items() if k != "providers"}
    providers, domains, used = {}, set(), {}
    have_local = False
    for name, conf in (seed.get("providers") or {}).items():
        where = f"{label} model seed, provider {name!r}"
        keysmod.check_provider(name)
        conf = dict(conf or {})
        if "apiKey" in conf:
            raise AgentboxError(f"{where}: remove `apiKey`; keys live only in ~/.config/agentbox/keys/ "
                                f"(`ab keys set {name}`)")
        for h in (conf.get("headers") or {}):
            if SECRET_HEADER.search(str(h)):
                raise AgentboxError(f"{where}: header {h!r} looks like a credential; use `ab keys set {name}`")
        if any(s.startswith("!") for s in _walk_strings(conf)):
            raise AgentboxError(f"{where}: `!command` values are not allowed in the seed")
        # `$NAME`/`${NAME}` is expanded from the agent's environment (Pi since 0.77, the OMP lineage): a header
        # `${AB_KEY_OPENAI}` on another provider's baseUrl would send that key there. agentbox writes the only
        # references itself (Tim, 18 Nov 2026).
        if any("$" in s for s in _walk_strings(conf)) or any("$" in str(h) for h in (conf.get("headers") or {})):
            raise AgentboxError(f"{where}: `$` is not allowed in the seed (it would expand an environment "
                                "variable, such as another provider's key); agentbox adds the key references")
        host = port = None
        if conf.get("baseUrl"):
            host, port = _host_of(conf["baseUrl"], where)
        ip = _ip(host) if host else None
        local = bool(model_host) and ip is not None and str(ip) == str(model_host) and port == int(model_port)
        if local:
            have_local = True
            if name in keys:
                conf["apiKey"] = keysmod.env_name(name)
                used[name] = keys[name]
            else:
                conf["apiKey"] = "none"
                warn(f"agentbox: {label} local model provider {name!r} has no key; if the server needs one, "
                     f"`ab keys set {name}`")
            providers[name] = conf
            continue
        if name not in keys:
            warn(f"agentbox: {label} provider {name!r} left out: no key (`ab keys set {name}`)")
            continue
        want = set(keysmod.PROVIDER_DOMAINS.get(name, []))
        if host and ip is None:
            want.add(host.lower())
        elif ip is not None and not ip.is_loopback:
            warn(f"agentbox: {label} provider {name!r} left out: {host} is not reachable from a session "
                 "(only public names and the local model server are)")
            continue
        if not want and not (ip is not None and ip.is_loopback):
            warn(f"agentbox: {label} provider {name!r} left out: no known API domain and no baseUrl")
            continue
        conf["apiKey"] = keysmod.env_name(name)
        providers[name] = conf
        used[name] = keys[name]
        domains |= want
    if not have_local and model_host:
        conf = {"api": "openai-completions", "baseUrl": f"http://{model_host}:{int(model_port)}/v1"}
        if LOCAL_PROVIDER in keys:
            conf["apiKey"] = keysmod.env_name(LOCAL_PROVIDER)
            used[LOCAL_PROVIDER] = keys[LOCAL_PROVIDER]
        else:
            conf["apiKey"] = "none"
        providers = {LOCAL_PROVIDER: conf, **providers}
    for name in sorted(set(keys) - set(used)):
        warn(f"agentbox: key for {name!r} not used: no such provider in the {label} model seed")
    doc["providers"] = providers
    return doc, sorted(domains), used


# Prompt files OMP loads from its agent dir at start (review 30 Nov, #5; OMP 18.13.3: a SYSTEM.md replaces the
# system prompt, the others add to it, set the personality, the watchdog or the title prompt). The agent dir is
# per-project writable state, so a file left there by one session would steer every later one: moved to the
# inbox before each start, as Pi's are (an empty read-only file is not an option: an existing file, even
# empty, IS the prompt). AGENTS.md is generated and mounted read-only.
LOADED_AT_START = ("SYSTEM.md", "SYSTEM_TEMPLATE.md", "RULES.md", "APPEND_SYSTEM.md", "PERSONALITY.md",
                   "WATCHDOG.md", "TITLE_SYSTEM.md")


def move_loaded_files(sess, agent_dir, names, label):
    """Move what the agent would load from its per-project agent dir at start into the inbox, each with a
    provenance sidecar saying it was moved at start (review 30 Nov, #14: teardown gives sidecars only to items
    that appeared DURING a session, so these had none). Returns the names moved."""
    import time
    from .. import profile
    inbox = sess.inbox
    moved = []
    for name in names:
        src = os.path.join(agent_dir, name)
        if not os.path.lexists(src):
            continue
        os.makedirs(inbox, mode=0o700, exist_ok=True)
        base = f"{sess.adapter.name}-agent-{time.strftime('%Y%m%d-%H%M%S')}-{name}"
        dst, n = os.path.join(inbox, base), 1
        while os.path.lexists(dst) or os.path.lexists(profile.sidecar_path(inbox, os.path.basename(dst))):
            n += 1
            dst = os.path.join(inbox, f"{base}.{n}")
        os.rename(src, dst)
        profile.write_sidecar(inbox, os.path.basename(dst), {
            "project": sess.project.name, "agent": sess.adapter.name, "session": "(an earlier session)",
            "moved_at_start_by": sess.name or "", "from": f"agent dir {name}",
            "preset": "?", "egress": "?", "reviewed": False,
            "added": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        moved.append(name)
    if moved:
        sess.warn(f"agentbox: moved {', '.join(moved)} from {label}'s per-project agent dir to the inbox ({inbox}): "
                  f"{label} would have loaded {'it' if len(moved) == 1 else 'them'} at this start, so an earlier "
                  "session could steer this one. Review them there (`ab profile harvest`)")
    return moved


def context_prune_note(agent_dir, label):
    """A line for the session start when pi-context-prune's saved settings send summaries to a chosen model
    (review 30 Nov, #6). Its `/pruner` command saves the user's choice in `<agent dir>/context-prune/settings.json`,
    per-project state a session writes; moving the file aside each start would wipe a real choice, so it is
    reported instead (decisions.md, 30 Nov). The summarizer can only be a model of this session's registry,
    i.e. a provider that has a key here. None when it is the default (the session's own model)."""
    path = os.path.join(agent_dir, "context-prune", "settings.json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            doc = json.loads(f.read(1 << 16) or b"{}")
    except (OSError, ValueError):
        return None
    model = doc.get("summarizerModel") if isinstance(doc, dict) else None
    if not isinstance(model, str) or model in ("", "default"):
        return None
    shown = "".join(c if c.isprintable() else "?" for c in model)[:120]
    return (f"agentbox: pi-context-prune in this project sends conversation summaries to {shown!r}, not the "
            f"session's model (set by `/pruner` in {label}'s per-project state, context-prune/settings.json). "
            "`/pruner` changes it back to `default`")


def _prepare_file(path):
    """An empty regular file as a mount point in the state dir (replacing a symlink the agent may have left)."""
    if os.path.islink(path) or (os.path.lexists(path) and not os.path.isfile(path)):
        if os.path.isdir(path) and not os.path.islink(path):
            raise AgentboxError(f"{path} is a directory; expected a file")
        os.unlink(path)
    if not os.path.exists(path):
        write_private(path, "", atomic=False)


class OmpAdapter(Adapter):
    def extra_profile_notes(self, inbox, kept=True):
        """Autolearn still works; what changes is where its output ends up."""
        where = (f"at the end of the session everything in it is moved to `{inbox}` for the user to review "
                 f"with `ab profile harvest` -- so learning something is worth doing, it just does not "
                 f"become a shared skill until a person promotes it"
                 if kept else "this session keeps nothing, so anything learned has to go in your reply")
        return [f"- `{C_OMP}/{AUTOLEARN_DIR}` is where your own learned skills go (autolearn writes there, "
                f"and only there). It starts empty every session and is not kept: {where}. "
                f"`{C_OMP}/agent/skills` and the other authored directories are the shared profile, "
                f"read-only."]

    def mcp_server(self, sess, setup, name, server):
        """A generated `.mcp.json` for this session in the run dir, mounted at `agent/.mcp.json` in place of
        the user's seed (merged in when there is one) or the empty cover. The format is the Claude-compatible
        `{"mcpServers": {...}}` OMP reads from that path."""
        s = sess.settings
        dst = os.path.join(C_OMP, "agent/.mcp.json")
        seed = os.path.join(s.seed_dir(self.name), "mcp.json")
        doc = {}
        if os.path.isfile(seed) and not os.path.islink(seed):
            try:
                with open(seed) as f:
                    doc = json.load(f)
            except ValueError as e:
                raise AgentboxError(f"{seed}: not valid JSON ({e})")
        if not isinstance(doc, dict):
            doc = {}
        servers = doc.get("mcpServers") if isinstance(doc.get("mcpServers"), dict) else {}
        servers[name] = server
        doc["mcpServers"] = servers
        path = os.path.join(s.session_run_dir(sess.name), "omp-mcp.json")
        write_private(path, json.dumps(doc, indent=1))
        setup.mounts[:] = [m for m in setup.mounts if m[1] != dst]
        _prepare_file(os.path.join(sess.state_dir, "agent", ".mcp.json"))
        setup.mounts.append((path, dst, True))

    def prepare_session(self, sess, sandbox_notes):
        s = sess.settings
        state = sess.state_dir
        agent_dir, logs_dir = os.path.join(state, "agent"), os.path.join(state, "logs")
        for d in (state, agent_dir, logs_dir):
            if os.path.islink(d):
                raise AgentboxError(f"{d} is a symlink; refusing to use it as session state")
            os.makedirs(d, mode=0o700, exist_ok=True)
        move_loaded_files(sess, agent_dir, LOADED_AT_START, "OMP")
        note = context_prune_note(agent_dir, "OMP")
        if note:
            sess.warn(note)

        seed_path = os.path.join(s.seed_dir(self.name), "models.yml")
        seed = None
        if not os.path.isfile(seed_path):
            sess.warn(missing_models_note(seed_path, "OMP"))
        else:
            with open(seed_path) as f:
                try:
                    seed = miniyaml.loads(f.read())
                except AgentboxError as e:
                    raise AgentboxError(f"{seed_path}: {e}")
        doc, domains, used = build_models(seed, keys=keysmod.present(s), model_host=s.model_host,
                                          model_port=s.model_port, warn=sess.warn)
        run_dir = s.session_run_dir(sess.name)
        gen = {}
        for fn, text in (("models.yml", miniyaml.dumps(doc)), ("AGENTS.md", sandbox_notes + _omp_notes(doc)
                                                                    + profile_instructions(s, self.name, not sess.profile_off[0]))):
            path = os.path.join(run_dir, f"omp-{fn}")
            write_private(path, text)
            gen[fn] = path
        # ~/.omp is a tmpfs owned by the session user (run/, caches, logs of this session), with the named
        # pieces mounted on top; without it the runtime creates it root-owned and OMP cannot write there.
        setup = SessionSetup(mount_root=C_OMP, tmpfs=[C_OMP], model_domains=domains, keys=used)
        setup.env.update({"PATH": PATH, "PIP_CACHE_DIR": "/tmp/pip-cache", **PI_LENS_NO_INSTALL})
        on = not sess.profile_off[0]
        mounts = plugin_mounts(s, sess.warn, plugins=on)
        plugin_notes(s, sess.warn, sess.image_labels(), plugins=on)
        setup.mounts.append((agent_dir, os.path.join(C_OMP, "agent"), False))
        setup.mounts.append((logs_dir, os.path.join(C_OMP, "logs"), False))
        setup.mounts += [(src, dst, True) for src, dst in mounts]
        for rel in CODE_DIRS:
            setup.ro_empty_dirs.append(os.path.join(C_OMP, rel))
        if sess.project.value("approvals") != "off":
            overlay = os.path.join(run_dir, "omp-lockdown.yml")
            write_private(overlay, LOCKDOWN_SETTINGS)
            setup.mounts.append((overlay, LOCKDOWN_OVERLAY, True))
            root = sess.project.root
            setup.project_covers += [os.path.join(root, rel) for rel in REPO_CODE
                                     if os.path.lexists(os.path.join(root, rel))]
        privacy = os.path.join(run_dir, "omp-privacy.yml")
        write_private(privacy, PRIVACY_SETTINGS)
        setup.mounts.append((privacy, PRIVACY_OVERLAY, True))
        setup.env[CONFIG_FILES_ENV] = PRIVACY_OVERLAY
        empty = os.path.join(run_dir, "omp-empty")
        write_private(empty, "")
        user_dsts = {os.path.join(C_OMP, rel) for fn, rel in USER_FILES
                     if os.path.isfile(os.path.join(s.seed_dir(self.name), fn))
                     and not os.path.islink(os.path.join(s.seed_dir(self.name), fn))}
        for rel in CODE_FILES:
            dst = os.path.join(C_OMP, rel)
            if dst not in user_dsts:
                _prepare_file(os.path.join(agent_dir, os.path.basename(rel)))
                setup.mounts.append((empty, dst, True))
        missing = []
        for fn, rel in USER_FILES:
            src = os.path.join(s.seed_dir(self.name), fn)
            if os.path.isfile(src) and not os.path.islink(src):
                if rel.startswith("agent/"):
                    _prepare_file(os.path.join(agent_dir, os.path.basename(rel)))
                setup.mounts.append((src, os.path.join(C_OMP, rel), True))
                if fn == "config.yml":
                    setup.env[CONFIG_FILES_ENV] = f"{PRIVACY_OVERLAY}:{CONFIG_OVERLAY}"
            else:
                missing.append(fn)
        if missing:
            sess.warn(_missing_seeds_note(missing, s.seed_dir(self.name)))
        for fn, path in gen.items():
            _prepare_file(os.path.join(agent_dir, fn))
            setup.mounts.append((path, os.path.join(C_OMP, "agent", fn), True))
        return setup


def missing_models_note(seed_path, label):
    """Review 30 Nov, #15: a missing (or symlinked) model seed was silent, and the session simply had no providers
    but the local model server."""
    what = "is a symlink, which is not followed" if os.path.islink(seed_path) and os.path.exists(seed_path) \
        else "does not exist"
    return (f"agentbox: {seed_path} {what}, so {label} gets no model providers but the local model server (if "
            "`model_host` is set). Write the providers there (keyless) and `ab keys set <provider>` their keys.")


def _missing_seeds_note(missing, seed_dir):
    """One line per start about the optional seeds that are not there, worded for what is actually
    missing: the config.yml advice (its purpose, and where the old one was) only when config.yml is."""
    these = " or ".join(missing)
    them = "it" if len(missing) == 1 else "them"
    note = (f"agentbox: no {these} in {seed_dir}; OMP starts without {them}, on its own defaults. "
            f"Create {them} there yourself")
    if "config.yml" in missing:
        note += (" -- config.yml is OMP's own config (a default model, for one), and it used to be read from "
                 f"the host's ~/.omp: `cp ~/.omp/agent/config.yml {seed_dir}/` if you want what you had")
    elif "mcp.json" in missing:
        note += " if you want MCP servers in sessions (OMP's .mcp.json format)"
    return note + "."


def _omp_notes(doc):
    names = ", ".join(sorted(doc.get("providers", {}))) or "none"
    return ("\n## OMP in this sandbox\n\n"
            f"- Model providers configured for this session: {names}. Other providers have no key here.\n"
            "- Provider keys go through `ab keys` (regenerated into a keyless models.yml that is never mounted). "
            "The host's config.yml comes from agentbox's own config, not from the host's ~/.omp; it is mounted "
            "read-only at `~/.omp/agentbox-config.yml` and applied through `PI_CONFIG_FILES` as an overlay "
            "ABOVE `~/.omp/agent/config.yml`, so its values win. `~/.omp/agent/config.yml` is this project's "
            "own, writable state: OMP saves settings there. The plugins are read-only too — never put secrets "
            "in any of them.\n"
            "- `~/.omp/agent/models.yml` and this file are read-only and regenerated each session.\n"
            "- `~/.omp/plugins` is the installed plugin tree, mounted read-only from the host's "
            "`~/.config/agentbox/omp/plugins` (`ab profile install omp` builds it; nothing in a session can "
            "change it). Install Python packages with `pip install --user` or into a project virtualenv "
            "instead.\n"
            "- The browser tool uses the system Chromium through the proxy.\n")


ADAPTER = OmpAdapter(
    name="omp",
    image="localhost/agentbox-omp:latest",
    command=["omp"],
    model_domains=[],
    env={"NO_UPDATE_NOTIFIER": "1"},
    required_tools=["bash", "git", "omp", "bun", "python", "chromium", "podman", "podman-compose"],
    approvals_off_args=["--approval-mode=yolo"],
    # With approvals on (lockdown), code shipped in the repo (.omp/, .claude/: extensions, hooks, tools, MCP
    # servers) must not run unasked. OMP cannot switch off only the repo's extensions (its native loader
    # reads .omp/ and ~/.omp/agent together), so lockdown drops extension discovery (Tim's plugins too) and
    # the overlay turns off project MCP config (decisions.md, 1 Oct).
    approvals_on_args=["--approval-mode=always-ask", "--no-extensions", f"--config={LOCKDOWN_OVERLAY}"],
    # The host-owned profile, read-only, at OMP's own load paths. Safe because autolearn writes only to
    # agent/managed-skills (AUTOLEARN_DIR above), never to agent/skills -- the question that held this back
    # until 29 Oct. If an installed OMP ever predates that split, these five mounts are what to drop.
    profile_mounts={d: f"{C_OMP}/agent/{d}" for d in PROFILE_DIRS},
    state_mirrors={f"{C_OMP}/agent": "agent"},      # ~/.omp/agent is a bind of <state>/agent
    # Autolearn's output: empty at the start of every session, harvested into the project's inbox at
    # teardown, and kept by nothing. A learned skill is a proposal, not something later sessions load.
    per_session_dirs=(("omp-managed-skills", f"{C_OMP}/{AUTOLEARN_DIR}"),),
    # The inbox IS wired: a read-write directory at a path OMP does not load from, inside its own agent dir
    # so it is in front of the agent. It is bound after `agent/` itself, so it survives that mount.
    inbox_mount=f"{C_OMP}/agent/inbox",
    proxy_url_env=["PUPPETEER_PROXY"],      # OMP passes only this to Chromium as --proxy-server
)
