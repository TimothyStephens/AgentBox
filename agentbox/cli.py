"""`ab` command line: the top-level parser, dispatch, and the once-per-boot gc. The verbs live in cli_<noun>.py
and are re-exported here."""
import argparse
import os
import sys

from . import config, layout, presets, session
from .errors import AgentboxError
from .podman import Podman
from . import cli_deploy, cli_keys, cli_profile, cli_project, cli_session
from .cli_project import (CLEAR_FLAGS, SECURITY_OVERRIDES, SETTING_FLAGS, UNSETTABLE,  # noqa: F401
                          _add_identity_args, _add_project_setting_args, _add_project_unset_args, _add_registered,
                          _apply_project_settings, _check, _given, _grant_kw, _grants_more, _history_secrets,
                          _parse_swap, _print_cleared, _print_effective, _print_granted, _refuse_if_live, _render,
                          _settle_grant_exposure, _settle_history_secrets, _state_summary, _unset_keys,
                          _validate_and_save, cmd_init, cmd_project_accept_grant_exposure,
                          cmd_project_accept_history_secrets, cmd_project_add, cmd_project_check, cmd_project_clean,
                          cmd_project_ls, cmd_project_purge, cmd_project_rm, cmd_project_reset_state, cmd_project_set,
                          cmd_project_show, cmd_project_sync, cmd_selftest, precheck_project_settings)
from .cli_common import warn
from .cli_session import (_dur, _require_registered, _resolve_session, cmd_attach, cmd_gc, cmd_kill,  # noqa: F401
                          cmd_ls, cmd_preview, cmd_run)
from .cli_profile import (_find_item, _inbox_rows, _link_in, cmd_image_build, cmd_profile_dismiss,  # noqa: F401
                          cmd_profile_harvest, cmd_profile_install, cmd_profile_promote)
from .cli_keys import cmd_keys_ls, cmd_keys_rm, cmd_keys_rotate, cmd_keys_set  # noqa: F401


def cmd_screen(s, a):
    """`ab screen`: the tmux workspace (agentbox/screen.py), every agent pane entering the sandbox through
    `ab session start`."""
    from . import screen
    return screen.VERBS[a.sub](s, a, out=print, err=warn)


def parser(settings=None):
    """The `ab` argparse parser. `settings` supplies the presets dir for `--preset` choices (built-ins without it).
    Raises AgentboxError for a broken preset file."""
    class raw(argparse.RawDescriptionHelpFormatter):
        """Keeps description and epilog line breaks; a minimum help column, which `-h` (hidden on every
        subcommand) used to set, so short verb names do not wrap onto lines of their own."""
        def __init__(self, prog, **kw):
            super().__init__(prog, **kw)
            self._action_max_length = 16
    # `--preset`'s choices and help come from the presets that actually exist, so an unknown name is
    # refused at parse time with the full list, user presets included.
    presets_map = presets.load_presets(settings.presets_dir) if settings else dict(presets.BUILTIN)
    preset_choices = presets.names_in_order(presets_map)

    def quiet_help(parser_obj):
        """`-h/--help` still works, but is not listed on every leaf screen (the top-level help shows it)."""
        for act in parser_obj._actions:
            if isinstance(act, argparse._HelpAction):
                act.help = argparse.SUPPRESS

    def ex(*lines):
        """Format an examples epilog block."""
        return "examples:\n" + "\n".join("  " + line for line in lines)

    def add(subparsers, name, summary, epilog=None):
        """A subparser whose one-line help also serves as its description, with an examples epilog that
        keeps its own line breaks."""
        sp = subparsers.add_parser(name, help=summary, description=summary, epilog=epilog, formatter_class=raw)
        quiet_help(sp)
        return sp

    def demote(subparsers, names):
        """Advanced verbs (or nouns): they still parse, but leave the listed block of `--help` for an
        `advanced:` section underneath, so the everyday ones read first. Returns [(name, summary)] in the
        order given, for `finish`."""
        rows = {}
        keep = []
        for act in subparsers._choices_actions:        # argparse's own list of what `--help` shows
            if act.dest in names:
                rows[act.dest] = act.help
            else:
                keep.append(act)
        subparsers._choices_actions[:] = keep           # the choice itself stays: it still parses
        return [(n, rows[n]) for n in names if n in rows]

    def finish(parser_obj, rows, what, heading=None):
        """Put the demoted entries into the parser's epilog, above its examples, under `heading` (default: the
        `advanced` one)."""
        if not rows:
            return
        import textwrap
        lines = [heading or f"advanced {what} (rarely needed; `--help` on each):"]
        for n, h in rows:
            lines.append(textwrap.fill(h, width=100, initial_indent=f"  {n:<26} ", subsequent_indent=" " * 29))
        parser_obj.epilog = "\n".join(lines) + "\n\n" + (parser_obj.epilog or "")

    p = argparse.ArgumentParser(
        prog="ab", formatter_class=raw,
        description="agentbox: run coding agents (Claude Code, OMP, Pi) in rootless podman sandboxes.",
        epilog="terms:\n"
               "  project  a saved setup: a code folder (its root) and a preset (network, podman, what is writable)\n"
               "  grant    a host folder a session mounts: the root, and any --data-ro/--data-rw folders\n"
               "  session  one live agent run in a project (one per project at a time)\n\n"
               "first run (after docs/INSTALL.md):\n"
               "  ab keys rotate claude                          store the token `claude setup-token` prints\n"
               "  ab project add web ~/repos/web --preset build  register a code folder\n"
               "  ab session start claude web                    run the agent; the session ends when you quit\n"
               "  ab screen start web                            or in tmux: Ctrl-b d leaves it running,\n"
               "                                                 `ab screen attach web` returns\n\n"
               "files: ~/.config/agentbox (settings, keys, profiles); ~/.local/share/agentbox (state, backups,\n"
               "  clones, logs). Reference: docs/USAGE.md in the agentbox source.")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="<command>")

    proj_noun = sub.add_parser(
        "project", help="register and configure projects", formatter_class=raw,
        description="register and configure projects (a code folder and a preset; `ab --help` defines the terms)",
        epilog=ex("ab project add web ~/repos/web --preset build", "ab project set web --egress open"))
    quiet_help(proj_noun)
    proj = proj_noun.add_subparsers(dest="sub", required=True, metavar="<verb>")
    cli_project.add_verbs(proj, add, ex, preset_choices, presets_map)
    finish(proj_noun, demote(proj, ['check', 'selftest', 'accept-grant-exposure', 'accept-history-secrets',
                                    'reset-state', 'purge', 'clean']), "verbs",
           "checks, repairs and cleanup (`--help` on each):")

    sess_noun = sub.add_parser(
        "session", help="start, list and end agent runs", formatter_class=raw,
        description="agent runs, one per project. `start` takes a project; the others a project or a session id.",
        epilog=ex("ab session start claude web", "ab session kill web"))
    quiet_help(sess_noun)
    sess = sess_noun.add_subparsers(dest="sub", required=True, metavar="<verb>")
    cli_session.add_verbs(sess, add, ex)
    finish(sess_noun, demote(sess, ['preview', 'gc']), "verbs", "less common (`--help` on each):")

    scr_noun = sub.add_parser(
        "screen", help="tmux workspaces: agent panes and host shells for a project",
        formatter_class=raw,
        description="tmux workspaces, one per project (`ab-<project>`): an agent pane per project (a builder and "
                    "optionally its reviewer) and host shells, laid out from ~/.config/agentbox/screen.toml. "
                    "Detach with Ctrl-b d; the agents keep running. End: `ab screen kill <p>`.",
        epilog=ex("ab screen start web web-review     a builder and its reviewer", "ab screen attach web"))
    quiet_help(scr_noun)
    scr = scr_noun.add_subparsers(dest="sub", required=True, metavar="<verb>")
    from . import screen as _screen
    _screen.add_verbs(scr, add, ex)
    for verb in _screen.VERBS:
        scr.choices[verb].set_defaults(fn=cmd_screen)
    finish(scr_noun, demote(scr, ["layouts", "config"]), "verbs", "layout config (`--help` on each):")

    prof_p_noun = sub.add_parser(
        "profile", help="your skills for every session, and the inbox sessions write to",
        formatter_class=raw,
        description="Optional. A profile (~/.config/agentbox/<agent>/profile/, a clone of your profile repo) holds "
                    "the skills, sub-agents, commands and instructions every session loads read-only. Sessions "
                    "put what they want to keep in the project's inbox, which nothing loads; these commands "
                    "review it. See docs/PERSONALIZATION.md.",
        epilog=ex("ab profile harvest", "ab profile promote web/skills-deploy --as skills/deploy"))
    quiet_help(prof_p_noun)
    prof_p = prof_p_noun.add_subparsers(dest="sub", required=True, metavar="<verb>")
    cli_profile.add_verbs(prof_p, add, ex)

    img_p_noun = sub.add_parser(
        "image", help="your own image layer on top of an agent's image", formatter_class=raw,
        description="Optional: your own layer (a toolchain, a linter, a CLI) on top of an agent's image, built from\n"
                    "~/.config/agentbox/<agent>/profile/Containerfile, which must start `ARG BASE` then `FROM ${BASE}`.\n"
                    "A build that breaks the agent is discarded. After an agent image update, build it again.",
        epilog=ex("ab image build claude", "ab image build omp --force"))
    quiet_help(img_p_noun)
    img_p = img_p_noun.add_subparsers(dest="sub", required=True, metavar="<verb>")
    cli_profile.add_image_verbs(img_p, add, ex)

    ks_noun = sub.add_parser(
        "keys", help="the Claude token and provider API keys", formatter_class=raw,
        description="model credentials, kept under ~/.config/agentbox/ (never in a grant).\n"
                    "Claude Code uses a subscription token (`rotate`). OMP and Pi use provider API keys (`set`): a\n"
                    "session gets the keys its providers in ~/.config/agentbox/omp/models.yml need (Pi reads that\n"
                    "file too; its format: docs/PERSONALIZATION.md), as the environment variable AB_KEY_<PROVIDER>\n"
                    "(upper case, `-` as `_`). New sessions pick up a change.",
        epilog=ex("ab keys rotate claude", "ab keys set openai"))
    quiet_help(ks_noun)
    ks = ks_noun.add_subparsers(dest="sub", required=True, metavar="<verb>")
    cli_keys.add_verbs(ks, add, ex)

    cli_deploy.add_command(sub, add, ex)

    # Everyday nouns first; the setup nouns still parse but list under their own heading.
    finish(p, demote(sub, ["profile", "image"]), "commands", "setup commands (optional; `--help` on each):")
    return p


GC_ON_FIRST_USE = {"cmd_run", "cmd_selftest", "cmd_ls"}


def gc_once_per_boot(s):
    """Run `session.gc` on the launcher's first use after boot, tracked by a marker named after the kernel's
    boot id in the run dir. Returns True if it ran. A gc failure agentbox reports (AgentboxError, such as a
    podman timeout) is a warning, not an error; anything else propagates."""
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            boot = f.read().strip()
    except OSError:
        return False
    marker = os.path.join(s.run_dir, f".gc-{boot}")
    if os.path.exists(marker):
        return False
    # A slow sweep (a large image store can outlast the podman timeout) must not fail the command it rides on;
    # the boot is marked done anyway so the next command does not wait again.
    try:
        removed = session.gc(s, Podman(s.podman), warn=warn)
    except AgentboxError as e:
        warn(f"ab: first use since boot: the storage sweep did not finish ({e}); this session starts "
             f"without it. `ab session gc` runs it by hand, with time.")
        removed = []
    if removed:
        warn(f"ab: first use since boot: removed what dead sessions left: {' '.join(removed)}")
    os.makedirs(s.run_dir, mode=0o700, exist_ok=True)
    with open(marker, "w"):
        pass
    return True


def main(argv=None):
    """Run `ab` with `argv` (default sys.argv[1:]); returns the exit status (2 on an AgentboxError, 130 on Ctrl-C)."""
    argv = list(sys.argv[1:] if argv is None else argv)
    # `ab session start ... -- <args>` passes everything after the first `--` to the agent/shell. Split it off
    # before argparse so the positionals and flags on the left parse normally (a REMAINDER would swallow --shell).
    passthrough = []
    if argv[:2] == ["session", "start"] and "--" in argv:
        i = argv.index("--")
        argv, passthrough = argv[:i], argv[i + 1:]
    try:
        s = config.load()
        built = parser(s)          # the parser reads the presets, so a broken preset file reports cleanly
    except AgentboxError as e:
        print(f"ab: {e}", file=sys.stderr)
        return 2
    try:
        layout.migrate(s, warn)    # a flat data dir moves into projects/ once (layout.py)
    except OSError as e:
        print(f"ab: could not move the data directory's project state into {s.projects_dir}: {e}",
              file=sys.stderr)
        return 2
    a = built.parse_args(argv)
    if getattr(a, "fn", None) is cmd_run:
        a.passthrough = passthrough
    try:
        if a.fn.__name__ in GC_ON_FIRST_USE:
            gc_once_per_boot(s)
        rc = a.fn(s, a)
        return rc or 0
    except AgentboxError as e:
        print(f"ab: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
