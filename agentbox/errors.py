"""The one exception type the CLI reports as a plain message."""


class AgentboxError(Exception):
    """A refusal or failure to report to the user, without a traceback."""
