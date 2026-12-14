"""Presets: named bundles of per-project settings, merged with project overrides.

Rules beyond a plain merge:
  * egress is `open` only when the project's own entry says so; a preset reference alone resolves to at
    most `packages`. A preset that declares `egress = "open"` (research, build-open) has it written onto
    the entry at registration/edit time -- see materialize_open_egress for why, and for what a hand-written
    entry resolves to;
  * `lockdown` is a ceiling: an override may tighten it, never loosen it (including podman.live and
    observe_logs);
  * a user preset file under a new name inherits lockdown's restrictive values for every key it omits.
"""
import os

from . import projectkeys
from .config import load_toml
from .errors import AgentboxError

# Every one of these is derived from projectkeys.KEYS, the single settings table: which keys a preset may
# set, their allowed values, and the looseness order a ceiling compares on.
SETTINGS = projectkeys.PRESET_SETTINGS
# Ordered keys that are NOT preset settings, so the ceiling checks them against the project entry itself
# (observe_logs). Security-relevant ones only: `profile` is ordered but turning it on grants nothing.
ORDERED_NON_SETTINGS = tuple(k.name for k in projectkeys.KEYS
                             if k.values and k.kind != "preset" and k.security)
ALLOWED = projectkeys.ALLOWED
LOOSENESS = projectkeys.LOOSENESS
EGRESS = projectkeys.BY_NAME["egress"].values
PODMAN_TIERS = projectkeys.PODMAN_TIERS

# "pods" and "python" are aliases of "build" and "script": separate entries holding identical values (see ALIASES).
BUILTIN = {
    # `ceiling` is preset metadata, not a project setting: overrides may only tighten this preset. An
    # attribute rather than a name test, so a user's own preset can be one too.
    "lockdown": {"compose": "ro", "egress": "locked", "podman": {"tier": "none"}, "caps": "refused",
                 "secrets": "locked", "approvals": "on", "data": "ro-only", "code": "rw", "ceiling": True},
    "build": {"compose": "rw", "egress": "packages", "podman": {"tier": "dev", "live": "observe"},
              "caps": "refused", "secrets": "masked", "approvals": "off", "data": "declared", "code": "rw"},
    "pods": {"compose": "rw", "egress": "packages", "podman": {"tier": "dev", "live": "observe"},
             "caps": "refused", "secrets": "masked", "approvals": "off", "data": "declared", "code": "rw"},
    "build-open": {"compose": "rw", "egress": "open", "podman": {"tier": "dev", "live": "observe"},
                   "caps": "refused", "secrets": "masked", "approvals": "off", "data": "declared", "code": "rw"},
    "script": {"compose": "ro", "egress": "packages", "podman": {"tier": "none"}, "caps": "refused",
               "secrets": "masked", "approvals": "off", "data": "declared", "code": "rw"},
    "python": {"compose": "ro", "egress": "packages", "podman": {"tier": "none"}, "caps": "refused",
               "secrets": "masked", "approvals": "off", "data": "declared", "code": "rw"},
    "research": {"compose": "ro", "egress": "open", "podman": {"tier": "none"}, "caps": "refused",
                 "secrets": "masked", "approvals": "off", "data": "declared", "code": "rw"},
    # research's values with the project root read-only and packages egress (D3): read and plan, never edit.
    # The plan goes to a data_rw grant outside the root (D1); no podman (the dev tier is refused, D2).
    "planner": {"compose": "ro", "egress": "packages", "podman": {"tier": "none"}, "caps": "refused",
                "secrets": "masked", "approvals": "off", "data": "declared", "code": "ro"},
    "operate": {"compose": "ro", "egress": "packages", "podman": {"tier": "none", "live": "observe"},
                "caps": "refused", "secrets": "masked", "approvals": "off", "data": "ro-only", "code": "rw"},
    "analysis-offline": {"compose": "ro", "egress": "locked", "podman": {"tier": "none"}, "caps": "refused",
                         "secrets": "masked", "approvals": "off", "data": "ro-only", "code": "rw"},
}

# One line each, for `--preset`'s --help and the unknown-preset error. Aliases say so.
DESCRIPTIONS = {
    "lockdown": "review only: model API only, no podman, the agent asks before acting",
    "build": "build, run and test the project's own dev stack (package registries)",
    "pods": "alias of build",
    "build-open": "like build, plus the open web",
    "script": "scripts and data processing, no podman (package registries)",
    "python": "alias of script",
    "research": "review, plan and research on the open web; no podman; root writable",
    "planner": "read and plan, never edit: root read-only, plans go to a --data-rw folder; no podman",
    "operate": "inspect the deployed stack (observe tier); data folders read-only",
    "analysis-offline": "sensitive data: model API only, no podman, data folders read-only",
}


# Both names exist in BUILTIN (so provenance still reads "preset pods"); this map tells the preset-change check
# that moving between them is a rename, not a change of posture.
ALIASES = {"pods": "build", "python": "script"}


def canonical(name):
    """The canonical name of a preset: `pods` and `python` are second names for `build` and `script`."""
    return ALIASES.get(name, name)


def same_preset(old, new, presets_map):
    """Do these two preset names mean the same thing? True for a name against itself, and for an alias
    against its target — as long as both still resolve to the same values. A user's own `pods.toml` that
    has drifted from `build` is therefore treated as a different preset, fail-closed: switching between
    them clears the overrides rather than letting them carry into a posture they were not set against."""
    if old == new:
        return True
    if canonical(old) != canonical(new):
        return False
    values = presets_map.get(old)
    return values is not None and values == presets_map.get(new)


def names_in_order(presets_map):
    """Built-ins first, in the order they are defined above (lockdown, build, ... analysis-offline), then
    any user presets alphabetically."""
    return [n for n in BUILTIN if n in presets_map] + sorted(set(presets_map) - set(BUILTIN))


def describe(presets_map, sep="; "):
    """Every preset that actually exists, with its one-line description: `--preset`'s help, and the list an
    unknown preset name is answered with."""
    return sep.join(f"{n} — {DESCRIPTIONS.get(n, 'custom preset')}" for n in names_in_order(presets_map))


def table(presets_map):
    """Every preset that exists, one per line with its description, aliases folded onto their target: the
    preset list in `ab project init/add/set --help`."""
    aliases = {}
    for alias, target in ALIASES.items():
        if alias in presets_map:
            aliases.setdefault(target, []).append(alias)
    rows = [(n + (f" ({', '.join(aliases[n])})" if n in aliases else ""), DESCRIPTIONS.get(n, "your own preset"))
            for n in names_in_order(presets_map) if n not in ALIASES]
    width = max(len(n) for n, _ in rows)
    return "\n".join(f"  {n:<{width}}  {d}" for n, d in rows)


def materialize_open_egress(entry, presets):
    """A preset whose definition declares `egress = "open"` gets that written onto the project's own
    registry entry when the project is registered or edited (`ab project init` / `ab project add` / `ab project
    set`), unless an explicit --egress was given.

    The invariant: open egress is never granted by live reference to a preset. effective() demotes a
    preset-sourced "open" back to "packages", so the only thing that actually opens a project is an egress
    key on its own entry -- visible in projects.toml and printed by `ab project show` as project-sourced.
    Three consequences, all deliberate:

      * editing a preset file to say "open" later does not open any already-registered project;
      * a hand-written registry entry with `preset = "research"` and no egress key resolves to `packages`
        (fail-closed), not open;
      * the open default is an attribute of the preset definition, so a user's own `research.toml` that
        says `egress = "locked"` stays locked -- there is no separate name list to fall out of step.
    """
    name = entry.get("preset")
    if name in presets and presets[name].get("egress") == "open" and "egress" not in entry:
        entry["egress"] = "open"


def load_presets(presets_dir):
    """{name: values} for the built-ins plus every `<name>.toml` in `presets_dir`. A file named after a
    built-in customises it; a new name inherits lockdown's values for every key it omits; either is a ceiling
    unless it says `ceiling = false`. Raises AgentboxError for a redefined lockdown or an invalid value."""
    presets = {k: dict(v) for k, v in BUILTIN.items()}
    if os.path.isdir(presets_dir):
        for fn in sorted(os.listdir(presets_dir)):
            if not fn.endswith(".toml"):
                continue
            name = fn[:-5]
            custom = load_toml(os.path.join(presets_dir, fn))
            if name == "lockdown":
                raise AgentboxError("the lockdown preset cannot be redefined")
            # A new name inherits lockdown's values, so a minimal user file is fail-closed.
            base = dict(presets.get(name, BUILTIN["lockdown"]))
            base.update(custom)
            # Fail-closed: a preset a user file defines or modifies is a ceiling (overrides may only
            # tighten it) unless the file turns that off explicitly.
            base.setdefault("ceiling", True)
            _validate(base, f"preset {name}")
            presets[name] = base
    return presets


def _validate(values, where):
    """Every value a preset (or a project override of one) may hold, checked by the table's own validator
    for that key. `exec` stays a known podman value so its message is "not built" rather than "bad value",
    and it is refused wherever a project is defined or loaded, not only when a session is prepared."""
    for k, v in values.items():
        if k == "ceiling":                       # preset metadata, not a project setting
            if not isinstance(v, bool):
                raise AgentboxError(f"{where}: ceiling must be true or false")
            continue
        if k not in SETTINGS:
            raise AgentboxError(f"{where}: unknown setting {k!r}")
        values[k] = projectkeys.validate_value(k, where, v)     # normalised: a stored caps "opt-in" reads "refused"


def effective(project_name, project, presets):
    """Return {setting: (value, source)} for a project. Raises AgentboxError for an unknown preset, an
    invalid override, an override that loosens a ceiling preset, or a data_rw grant under `data = ro-only`."""
    preset_name = project.get("preset")
    if preset_name not in presets:
        raise AgentboxError(f"project {project_name}: unknown preset {preset_name!r}; choose one of:\n  "
                            + describe(presets, sep="\n  "))
    preset = presets[preset_name]
    overrides = {k: v for k, v in project.items() if k in SETTINGS}
    _validate(overrides, f"project {project_name}")

    out = {k: (v, f"preset {preset_name}") for k, v in preset.items() if k in SETTINGS}
    for k, v in overrides.items():
        out[k] = (v, "project")

    if out["egress"][0] == "open" and out["egress"][1] != "project":
        out["egress"] = ("packages", f"preset {preset_name} (open only when the project says so)")

    if preset.get("ceiling"):
        # Every comparison runs through the settings table's looseness order, so any ordered key is covered.
        def refuse(key, value, limit, *, from_preset):
            why = (f"the preset's own value is {limit!r}" if from_preset
                   else f"a ceiling allows only the tightest value for it, {limit!r}")
            trust = (f". {key} is for an agent you trust with real secrets or live data; a ceiling preset such "
                     "as lockdown is for a repository you do not trust" if key in ("data_env", "data_bind") else "")
            raise AgentboxError(f"project {project_name}: preset {preset_name} is a ceiling; {key} = "
                                f"{value!r} would loosen it ({why}); switch to another preset to loosen{trust}")

        for key, value in overrides.items():
            limit = preset.get(key, projectkeys.BY_NAME[key].tightest)
            if projectkeys.is_looser(key, value, limit):
                refuse(key, value, limit, from_preset=key in preset)
        for key in ORDERED_NON_SETTINGS:          # observe_logs: ordered, but not a preset setting
            if key in project:
                limit = projectkeys.BY_NAME[key].tightest
                if projectkeys.is_looser(key, project[key], limit):
                    refuse(key, project[key], limit, from_preset=False)
    if out["data"][0] == "ro-only" and project.get("data_rw"):
        raise AgentboxError(f"project {project_name}: preset {preset_name} allows read-only data grants only")
    return out
