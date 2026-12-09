"""`python3 -m agentbox`: refuses Python below 3.11, notes on stderr a host run without `-P -s`
(install.runtime_note), then runs the CLI and exits with its status."""
import sys

if sys.version_info < (3, 11):  # noqa: UP036 -- the check is for an interpreter below the target
    sys.exit("agentbox needs Python 3.11+ (tomllib)")

from .install import runtime_note  # noqa: E402

if runtime_note():
    print(runtime_note(), file=sys.stderr)

from .cli import main  # noqa: E402

sys.exit(main())
