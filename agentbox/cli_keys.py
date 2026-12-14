"""`ab keys`: model tokens and provider API keys (the parser scaffolding is in cli.py)."""
import os

from . import adapters, keys, tokens
from .errors import AgentboxError


def cmd_keys_set(s, a):
    """`ab keys set <provider>`: prompt for and store a provider's API key (not for claude)."""
    if a.provider == "claude":
        raise AgentboxError("Claude Code uses a subscription token: `ab keys rotate claude`")
    keys.set_key(s, a.provider)


def cmd_keys_ls(s, a):
    """`ab keys ls`: print each provider with a key, its variable and domains, and the Claude token's state."""
    found = keys.present(s)
    for provider in found:
        known = ", ".join(keys.PROVIDER_DOMAINS.get(provider, [])) or "domain from the model config's baseUrl"
        print(f"{provider:<16} {keys.env_name(provider):<24} {known}")
    tok = s.token_file("claude")
    print(f"{'claude (token)':<16} {'CLAUDE_CODE_OAUTH_TOKEN':<24} "
          f"{'set' if os.path.exists(tok) else 'not set'} ({tok})")


def cmd_keys_rm(s, a):
    """`ab keys rm <provider>`: remove the provider's key file."""
    keys.remove(s, a.provider)


def cmd_keys_rotate(s, a):
    """`ab keys rotate claude`: replace the Claude subscription token."""
    if a.agent != "claude":
        raise AgentboxError("only `ab keys rotate claude` is supported")
    tokens.rotate(s.token_file(a.agent), a.agent)


def add_verbs(ks, add, ex):
    """The `ab keys` subparsers, built with the CLI's own `add` and `ex` helpers (as screen.add_verbs is)."""
    x = add(ks, "rotate", "set or replace the Claude token: run `claude setup-token` on this host, then paste it at the prompt",
            ex("ab keys rotate claude"))
    # Only the agents that take a subscription token.
    x.add_argument("agent", choices=[n for n in adapters.NAMES if adapters.get(n).token_env],
                   help="the agent whose token to set (only claude takes one)")
    x.set_defaults(fn=cmd_keys_rotate)
    x = add(ks, "set", "set or replace a provider's API key (prompts; use a dedicated, spend-capped key)",
            ex("ab keys set openai"))
    x.add_argument("provider", help="the provider name; its key becomes AB_KEY_<PROVIDER> in sessions "
                                    "(you are prompted for the value, which is never on the command line)")
    x.set_defaults(fn=cmd_keys_set)
    add(ks, "ls", "list providers that have a key (names only, never values)",
        ex("ab keys ls")).set_defaults(fn=cmd_keys_ls)
    x = add(ks, "rm", "remove a provider's key (revoke it at the provider too)", ex("ab keys rm openai"))
    x.add_argument("provider", help="the provider whose key file to remove")
    x.set_defaults(fn=cmd_keys_rm)
