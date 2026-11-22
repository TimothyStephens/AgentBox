"""Low findings of the 21 Nov whole-repo review (docs/reviews/2026-11-21-whole-verified.md) that have no
better home: name regexes, registry locking, hand-edited types, key-name collisions."""
import os
import threading
import time
import unittest
from unittest import mock

from agentbox import keys, projectkeys, registry
from agentbox.errors import AgentboxError

from .helpers import SettingsCase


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


class RegistryEditsAreLocked(SettingsCase):
    """#20: every registry edit was load-modify-save with no lock and one shared `.tmp`; `ab project set` in one
    terminal and `ab deploy` storing its address in another could lose an update or hit ENOENT on the rename."""

    def hold(self):
        import fcntl
        os.makedirs(self.cfg, exist_ok=True)
        fd = os.open(self.settings.registry_path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        return fd

    def release(self, fd):
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def waits_for_the_lock(self, fn):
        fd = self.hold()
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        time.sleep(0.4)
        still = t.is_alive()
        self.release(fd)
        t.join(10)
        self.assertTrue(still, "the edit did not wait for the registry lock")
        self.assertFalse(t.is_alive())

    def test_deploy_waits_for_the_lock_and_keeps_the_other_edit(self):
        from agentbox import deployrun
        self.project("web")
        self.waits_for_the_lock(lambda: deployrun.store_lan(self.settings, "web", "192.0.2.10", 8095))
        self.assertEqual(registry.load(self.settings.registry_path)["web"]["lan_addr"], "192.0.2.10")
        self.waits_for_the_lock(lambda: deployrun.store_adopted(self.settings, "web", ["web_data"]))
        self.assertEqual(registry.load(self.settings.registry_path)["web"]["deploy_adopted"], ["web_data"])

    def test_project_commands_hold_the_lock_from_load_to_save(self):
        from agentbox import cli_project
        self.project("p1")
        seen = []
        real = registry.save

        def save(path, projects):
            import fcntl
            fd = os.open(path + ".lock", os.O_RDWR)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                seen.append("unlocked")
            except BlockingIOError:
                seen.append("locked")
            finally:
                os.close(fd)
            return real(path, projects)
        with mock.patch.object(registry, "save", save):
            for argv in (("project", "set", "p1", "--egress", "packages"), ("project", "rm", "p1")):
                code, out = self.ab(*argv)
                self.assertEqual(code, 0, out)
        self.assertEqual(seen, ["locked", "locked"], cli_project)

    def test_the_temporary_is_unique_and_keys_are_quoted(self):
        import tomllib
        suffixes = []
        real = registry.write_private

        def wp(path, data, **kw):
            suffixes.append(kw.get("tmp_suffix", ".tmp"))
            return real(path, data, **kw)
        with mock.patch.object(registry, "write_private", wp):
            self.project("a")
            self.project("b")
        self.assertEqual(len(set(suffixes)), 2, suffixes)
        self.assertNotIn(".tmp", suffixes)
        text = registry.dump({"p": {"root": "/x", "odd key": "v", 'q"k': "w"}})
        self.assertEqual(tomllib.loads(text)["project"]["p"], {"root": "/x", "odd key": "v", 'q"k': "w"})
