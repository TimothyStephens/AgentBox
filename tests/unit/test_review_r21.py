"""Low findings of the 21 Nov whole-repo review (docs/reviews/2026-11-21-whole-verified.md) that have no
better home: name regexes, registry locking, hand-edited types, key-name collisions."""
import os
import threading
import unittest
from unittest import mock

from agentbox import keys, projectkeys, registry
from agentbox.errors import AgentboxError

from .helpers import SettingsCase


class NamesAreWholeStrings(unittest.TestCase):
    """`^...$` with re.match accepts a trailing newline, and `\\d` non-ASCII digits: names refuse both."""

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
    """Every registry edit is load-modify-save under a lock, with a temporary of its own: `ab project set` in one
    terminal and `ab deploy` storing its address in another must not lose an update or hit ENOENT on the
    rename.

    No test here waits by the clock: an editor counts as waiting once its non-blocking flock on the lock has
    failed (registry.locked tries that first), so a slow machine cannot make an unlocked edit pass or a locked
    one fail."""

    def setUp(self):
        super().setUp()
        import fcntl
        self.blocked = threading.Event()
        real = fcntl.flock

        def flock(fd, op):
            try:
                return real(fd, op)
            except BlockingIOError:
                self.blocked.set()
                raise
        patcher = mock.patch("fcntl.flock", flock)
        patcher.start()
        self.addCleanup(patcher.stop)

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
        self.blocked.clear()
        t = threading.Thread(target=fn, daemon=True)
        t.start()
        waited = self.blocked.wait(10)
        self.release(fd)
        t.join(10)
        self.assertTrue(waited, "the edit did not wait for the registry lock")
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

    def holder_edits_while_waiting(self, run):
        """Another editor holds the lock, having loaded the registry; while `run` (in this
        thread) waits, it saves its own change to p2 and releases. Both edits must survive: a command that
        loads before taking the lock, or takes none, writes back a registry without the holder's change, or
        has its own change overwritten by the holder's stale copy."""
        held, done = threading.Event(), threading.Event()
        err = []
        self.blocked.clear()

        def holder():
            try:
                fd = self.hold()
                reg = registry.load(self.settings.registry_path)
                held.set()
                if not self.blocked.wait(30):
                    err.append("the command never waited for the registry lock")
                reg["p2"]["preset"] = "lockdown"
                registry.save(self.settings.registry_path, reg)
                self.release(fd)
            except Exception as e:          # noqa: BLE001 -- reported below
                err.append(e)
                held.set()
            finally:
                done.set()
        t = threading.Thread(target=holder, daemon=True)
        t.start()
        self.assertTrue(held.wait(10))
        result = run()
        self.assertTrue(done.wait(10))
        t.join(10)
        self.assertEqual(err, [])
        reg = registry.load(self.settings.registry_path)
        self.assertEqual(reg["p2"]["preset"], "lockdown", "the lock holder's edit was lost")
        return result, reg

    def test_every_registry_command_keeps_the_lock_holders_edit(self):
        self.project("p2")
        cases = (
            (("project", "add", "p3", self.mkdir("projects", "p3"), "--preset", "script"),
             lambda reg: "p3" in reg),
            (("project", "set", "p1", "--preset", "script"), lambda reg: reg["p1"]["preset"] == "script"),
            (("project", "accept-grant-exposure", "p1"), lambda reg: "grant_exposure_accepted" not in reg["p1"]),
            (("project", "accept-history-secrets", "p1"), lambda reg: "history_secrets_accepted" not in reg["p1"]),
            (("project", "rm", "p1"), lambda reg: "p1" not in reg),
        )
        for argv, edited in cases:
            with self.subTest(cmd=argv[1]):
                self.project("p1", grant_exposure_accepted=["x"], history_secrets_accepted=["y"])
                reg = registry.load(self.settings.registry_path)
                reg["p2"]["preset"] = "python"
                reg.pop("p3", None)
                registry.save(self.settings.registry_path, reg)
                (code, out), reg = self.holder_edits_while_waiting(lambda: self.ab(*argv))
                self.assertEqual(code, 0, out)
                self.assertIn("waiting for another command", out)
                self.assertTrue(edited(reg), (argv, reg))

    def test_the_deploy_writers_keep_the_lock_holders_edit(self):
        from agentbox import deployrun
        self.project("web")
        self.project("p2")
        _r, reg = self.holder_edits_while_waiting(
            lambda: deployrun.store_lan(self.settings, "web", "192.0.2.10", 8095))
        self.assertEqual(reg["web"]["lan_addr"], "192.0.2.10")
        reg["p2"]["preset"] = "python"
        registry.save(self.settings.registry_path, reg)
        _r, reg = self.holder_edits_while_waiting(lambda: deployrun.store_adopted(self.settings, "web", ["web_data"]))
        self.assertEqual(reg["web"]["deploy_adopted"], ["web_data"])
        self.assertEqual(reg["web"]["lan_addr"], "192.0.2.10")

    def test_a_failed_save_leaves_no_temporary(self):
        """Each save has a temporary of its own, so a failed save removes its own: no later save would."""
        self.project("p1")
        reg = registry.load(self.settings.registry_path)
        with mock.patch("os.replace", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                registry.save(self.settings.registry_path, reg)
        self.assertEqual([n for n in os.listdir(self.cfg) if n.endswith(".tmp")], [])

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


class HandEditedTypes(SettingsCase):
    """A hand-edited value of the wrong type is an AgentboxError that names the key, not a traceback
    (`extra_domains = [1]` raising AttributeError) or stored as-is (`data_ro = "x"`)."""

    def test_registry_values_of_the_wrong_type_are_refused_by_name(self):
        cases = {"extra_domains": [1], "swap": "x", "data_ro": "/x", "data_rw": [1], "root": 5,
                 "build_memory": True, "deploy_binds": "/srv", "reviews": 3, "lan_addr": 1}
        for key, value in cases.items():
            with self.subTest(key=key):
                with self.assertRaises(AgentboxError) as cm:
                    projectkeys.validate_value(key, "project t", value)
                self.assertIn(key, str(cm.exception))
        self.assertEqual(projectkeys.validate_value("build_memory", "project t", 3 << 30), 3 << 30)
        self.assertEqual(projectkeys.validate_value("data_ro", "project t", ["/x"]), ["/x"])

    def test_a_bad_registry_entry_is_an_ab_error(self):
        self.project("p1", extra_domains=[1])
        code, out = self.ab("project", "show", "p1")
        self.assertEqual(code, 2, out)
        self.assertIn("extra_domains", out)
        self.assertNotIn("Traceback", out)

    def test_config_values_of_the_wrong_type_are_refused_by_name(self):
        for line, key in (('host_addrs = "192.0.2.1"', "host_addrs"), ("labels = [1]", "labels"),
                          ('backup_keep = "5"', "backup_keep"), ("keys_dir = 5", "keys_dir"),
                          ("image_playwright = 1", "image_playwright"), ("host_addrs = [1]", "host_addrs")):
            with self.subTest(line=line):
                with open(os.path.join(self.cfg, "agentbox.toml"), "w") as f:
                    f.write(line + "\n")
                from agentbox import config
                with self.assertRaises(AgentboxError) as cm:
                    config.load()
                self.assertIn(key, str(cm.exception))

    def test_numbers_where_a_size_or_count_is_meant_still_load(self):
        from agentbox import config
        with open(os.path.join(self.cfg, "agentbox.toml"), "w") as f:
            f.write("agent_cpus = 3\nagent_memory = 4294967296\nready_timeout = 2.5\nslice_warn_fraction = 1\n")
        s = config.load()
        self.assertEqual((s.agent_cpus, s.ready_timeout), (3, 2.5))


class KeysSetWithABrokenKeyFile(SettingsCase):
    """A broken key file -- even the one `ab keys set` is about to replace -- must not refuse the command that
    would fix it."""

    def test_a_broken_key_file_can_be_replaced(self):
        import io
        keys.set_key(self.settings, "openai", read=lambda _p: "k1", out=io.StringIO())
        path = keys.key_file(self.settings, "openai")
        os.chmod(path, 0o644)                      # broken: group/world readable
        with self.assertRaises(AgentboxError):
            keys.present(self.settings)
        asked = []
        keys.set_key(self.settings, "openai", read=lambda p: asked.append(p) or "k2", out=io.StringIO())
        self.assertTrue(asked)
        self.assertEqual(keys.present(self.settings), {"openai": path})

    def test_another_broken_key_file_does_not_block_setting_a_key(self):
        import io
        keys.set_key(self.settings, "openai", read=lambda _p: "k1", out=io.StringIO())
        os.chmod(keys.key_file(self.settings, "openai"), 0o644)
        keys.set_key(self.settings, "groq", read=lambda _p: "k2", out=io.StringIO())
        self.assertTrue(os.path.isfile(keys.key_file(self.settings, "groq")))


class KeyNamesThatShareAnEnvVar(SettingsCase):
    """`my-llm` and `my_llm` are both AB_KEY_MY_LLM, so one key would silently replace the other in a session."""

    def test_set_refuses_a_name_whose_variable_is_taken(self):
        keys.set_key(self.settings, "my-llm", read=lambda _p: "k1", out=open(os.devnull, "w"))
        with self.assertRaises(AgentboxError) as cm:
            keys.set_key(self.settings, "my_llm", read=lambda _p: "k2", out=open(os.devnull, "w"))
        self.assertIn("my-llm", str(cm.exception))
        self.assertIn("AB_KEY_MY_LLM", str(cm.exception))
        keys.set_key(self.settings, "my-llm", read=lambda _p: "k3", out=open(os.devnull, "w"))  # replacing is fine

    def test_loading_refuses_two_files_for_one_variable(self):
        keys.set_key(self.settings, "my-llm", read=lambda _p: "k1", out=open(os.devnull, "w"))
        d = keys.keys_dir(self.settings)
        fd = os.open(os.path.join(d, "my_llm"), os.O_WRONLY | os.O_CREAT, 0o600)
        os.write(fd, b"k2\n")
        os.close(fd)
        with self.assertRaises(AgentboxError) as cm:
            keys.present(self.settings)
        self.assertIn("AB_KEY_MY_LLM", str(cm.exception))


class HelpSaysWhatIsSupported(SettingsCase):
    def test_keys_rotate_offers_only_agents_with_a_subscription_token(self):
        """`ab keys rotate omp` is refused by argparse, not later, and tokens.py names `ab keys rotate claude`."""
        from agentbox import tokens
        code, out = self.ab("keys", "rotate", "omp")
        self.assertEqual(code, 2, out)
        self.assertIn("invalid choice", out)
        with self.assertRaises(AgentboxError) as cm:
            tokens.check_token_file(os.path.join(self.tmp, "absent"))
        self.assertIn("ab keys rotate claude", str(cm.exception))

    def test_the_data_env_help_names_the_env_files_the_masks_use(self):
        from agentbox import mounts
        code, out = self.ab("project", "set", "--help")
        self.assertEqual(code, 0, out)
        text = " ".join(out.split())
        start = text.index("the REAL env files")
        shown = text[start:text.index("instead of the masks", start)]
        self.assertEqual(sorted(shown.split("`")[1::2]), sorted(mounts.ENV_FILES))
        rest = text[start:text.index("stay masked", start)]
        for name in [*(p for p in mounts.MASK_FILES if p not in mounts.ENV_FILES), *mounts.MASK_DIRS]:
            self.assertIn(f"`{name}", rest)
