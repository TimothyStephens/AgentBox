"""Low findings of the 21 Nov whole-repo review (docs/reviews/2026-11-21-whole-verified.md) that have no
better home: name regexes, registry locking, hand-edited types, key-name collisions."""
import unittest

from agentbox import keys, projectkeys, registry
from agentbox.errors import AgentboxError


class NamesAreWholeStrings(unittest.TestCase):
    """#18: `^...$` with re.match accepted a trailing newline; `\\d` accepted non-ASCII digits."""

    def test_a_trailing_newline_is_refused(self):
        self.assertFalse(registry.NAME.fullmatch("foo\n"))
        with self.assertRaises(AgentboxError):
            registry.check_name("foo\n")
        with self.assertRaises(AgentboxError):
            registry.dump({"foo\n": {"root": "/x"}})
        with self.assertRaises(AgentboxError):
            keys.check_provider("foo\n")
        with self.assertRaises(AgentboxError):
            projectkeys._project_name("reviews", "t", "foo\n")
        with self.assertRaises(AgentboxError):
            projectkeys._ipv4("lan_addr", "t", "192.0.2.10\n")
        with self.assertRaises(AgentboxError):
            projectkeys._external_names("deploy_external", "t", ["net\n"])

    def test_a_non_ascii_digit_is_refused(self):
        with self.assertRaises(AgentboxError):
            projectkeys._ipv4("lan_addr", "t", "192.0.2.١٠")
        self.assertEqual(projectkeys._ipv4("lan_addr", "t", "192.0.2.10"), "192.0.2.10")
        self.assertEqual(keys.check_provider("my-llm"), "my-llm")
