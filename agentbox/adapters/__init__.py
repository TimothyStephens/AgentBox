"""Harness adapters: the only per-agent code.

An adapter declares what its agent needs; the launcher builds and hardens the container.
"""
from dataclasses import dataclass, field


@dataclass
class Adapter:
    """What one agent needs from a session: image, argv, model domains, state and profile layout. Subclasses
    override the hook methods below; the defaults do nothing, except `mcp_server`, which raises
    AgentboxError (an agent with no way to take a per-session MCP server)."""
    name: str
    image: str
    command: list                     # argv of the agent itself
    model_domains: list               # squid allowlist in every egress mode
    env: dict = field(default_factory=dict)
    token_env: str = ""               # env var the token file is exported as, if any
    state_mount: str = ""             # container path of the per-project state dir ("" = none)
    required_tools: list = field(default_factory=list)
    approvals_off_args: list = field(default_factory=list)
    approvals_on_args: list = field(default_factory=list)
    proxy_url_env: list = field(default_factory=list)  # extra variables set to the session proxy's URL
    # The host-owned profile (profile.py): {profile load DIRECTORY -> container path it is mounted READ-ONLY at;
    # one the profile lacks gets an empty read-only cover there, so list every directory the agent loads from},
    # and the items that cannot be read-only and are copied into the per-project state instead.
    profile_mounts: dict = field(default_factory=dict)
    profile_copies: tuple = ()
    instructions_name: str = ""        # the generated per-session instruction file, under state_mount
    migrate_to_inbox: tuple = ()       # per-project state names moved to the inbox once (now read-only)
    inbox_mount: str = ""              # container path of the project's inbox (read-write, never loaded)
    # {container path -> path relative to the per-project state dir}, for the container paths that ARE the
    # state dir or a part of it. The launcher uses this to create its own mount points there, so the
    # container runtime does not leave files it did not write in the state dir (session._own_mount_point).
    state_mirrors: dict = field(default_factory=dict)
    # [(name in the session run dir, container path)] mounted read-write and EMPTY for one session only:
    # a place the agent writes that is deliberately not kept. Harvested into the inbox at teardown.
    per_session_dirs: tuple = ()

    def agent_argv(self, approvals):
        """The agent's argv for `approvals` ("off" or "on")."""
        return list(self.command) + list(self.approvals_off_args if approvals == "off" else self.approvals_on_args)

    def seed_state(self, settings, state_dir, sandbox_notes, profile_on=True):
        """Prepare the per-project state dir at session start. Default: nothing.

        `profile_on` is false under `ab session start --no-profile` or `profile = "off"`: nothing may be taken from the
        host-owned profile, including the items it would normally COPY here rather than mount."""

    def prepare_session(self, sess, sandbox_notes):
        """Host-side work at session start that depends on the session (generated files, keys). Returns a
        SessionSetup. Default: nothing extra."""
        return SessionSetup()

    def extra_profile_notes(self, inbox, kept=True):
        """Agent-specific lines for the session notes about the profile and the inbox -- what is true of
        THIS agent's own writing paths. Default: none."""
        return []

    def redundant_state_copy(self, settings, name, path):
        """Is this per-project state file a copy of what the profile already holds, with nothing of its own?

        Such a file is deleted by the migration instead of being queued in the inbox: an inbox full of
        copies of the seed is noise, and noise is what stops a review queue being read. Default: no -- only
        an adapter that knows how it wrote the file can say. (`session.migrate_state_to_inbox`.)"""
        return False

    def mcp_server(self, sess, setup, name, server):
        """Give the harness one MCP server for this session (Toulmin's bridge). Each adapter knows where its
        agent reads MCP config; the default says it does not."""
        from ..errors import AgentboxError
        raise AgentboxError(f"agent {self.name} has no way to take a per-session MCP server")

    def mcp_remove(self, settings, project, name):
        """Undo `mcp_server` in the per-project state at teardown (nothing to do when the entry lived in a
        per-session file). Default: nothing."""

    def session_instructions(self, settings, sandbox_notes, profile_on=True):
        """The instruction file to generate for this session and mount read-only, or None for an agent that
        builds its own (OMP generates AGENTS.md in prepare_session). Default: none.

        With `profile_on` false the file still exists and still carries agentbox's own session notes -- those
        describe the sandbox the agent is in and are not the user's profile -- but nothing from the profile
        goes into it."""
        return None


@dataclass
class SessionSetup:
    """What an adapter adds to one session. The launcher audits all of it like its own mounts."""
    mounts: list = field(default_factory=list)          # (host src, container dst, read_only)
    mount_root: str = ""                                # every adapter mount dst must sit under this
    tmpfs: list = field(default_factory=list)           # container dirs (under mount_root) made user tmpfs
    ro_empty_dirs: list = field(default_factory=list)   # container dirs (under mount_root) covered empty, read-only
    env: dict = field(default_factory=dict)             # plain values only; never a secret
    model_domains: list = field(default_factory=list)   # added to the proxy's model allowlist
    keys: dict = field(default_factory=dict)            # provider -> host key file, exported at start
    verify: list = field(default_factory=list)          # callables run just before the container starts
    project_covers: list = field(default_factory=list)  # paths inside the project hidden (empty, read-only)


# Every agent, in one place: an agent missing from a per-agent loop is a silent no-op, not an error.
# tests/unit/test_gc_layers.py pins this against the adapters and the CLI.
NAMES = ("claude", "omp", "pi")


def get(name):
    """The Adapter for agent `name`. Raises AgentboxError for an unknown name."""
    from . import claude, omp, pi
    adapters = {"claude": claude.ADAPTER, "omp": omp.ADAPTER, "pi": pi.ADAPTER}
    if name not in adapters:
        from ..errors import AgentboxError
        raise AgentboxError(f"unknown agent {name!r} (known: {', '.join(sorted(adapters))})")
    return adapters[name]
