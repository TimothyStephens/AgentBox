"""make install: agentbox launcher plus an `ab` alias, never over someone else's `ab`."""
import io
import os
import subprocess
from unittest import mock

from agentbox import install

from .helpers import TempCase

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class Install(TempCase):
    def setUp(self):
        super().setUp()
        # These tests install into a temp dir; the session refusal below has its own test.
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("AGENTBOX_SESSION", None)

    def run_install(self, bindir, path_env=None, registry_path=None):
        out = io.StringIO()
        install.install(bindir, REPO, out=out, path_env=path_env if path_env is not None else bindir,
                        registry_path=registry_path or os.path.join(self.tmp, "no-registry.toml"))
        return out.getvalue()

    def test_a_module_in_the_current_directory_does_not_run(self):
        """`python3 -m agentbox` puts the current directory first on sys.path, and `ab` runs from inside grants
        an agent writes, so the launcher must drop it: an agent's `json.py` would run on the host at the next
        `ab` (see docs/decisions.md, "30 Nov 2026: the launcher runs a pinned interpreter with the current
        directory off sys.path (review 30 Nov, #3)")."""
        b = self.mkdir("bin")
        self.run_install(b)
        cwd = self.mkdir("grant")
        marker = os.path.join(self.tmp, "PLANTED-RAN")
        for mod in ("json", "types", "queue", "argparse", "agentbox"):
            body = f"open({marker!r}, 'w').write({mod!r})\n"
            if mod == "agentbox":
                os.makedirs(os.path.join(cwd, "agentbox"), exist_ok=True)
                with open(os.path.join(cwd, "agentbox", "__init__.py"), "w") as f:
                    f.write(body)
                with open(os.path.join(cwd, "agentbox", "__main__.py"), "w") as f:
                    f.write(body)
            else:
                with open(os.path.join(cwd, mod + ".py"), "w") as f:
                    f.write(body)
        for pp in ("", ":", cwd):           # an inherited PYTHONPATH (an empty entry is the cwd) is not used
            with self.subTest(PYTHONPATH=pp):
                p = subprocess.run([os.path.join(b, "ab"), "--help"], capture_output=True, text=True, cwd=cwd,
                                   env=dict(os.environ, PYTHONPATH=pp))
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertFalse(os.path.exists(marker), "a module planted in the current directory ran")

    def test_launcher_names_the_interpreter_and_isolates_it(self):
        text = install.launcher("/r e/po", "/usr/bin/python3.12")
        self.assertIn("/usr/bin/python3.12 -P -s -m agentbox", text)
        self.assertIn("PYTHONPATH='/r e/po' ", text)
        self.assertNotIn("$PYTHONPATH", text)

    def test_warns_when_a_grant_holds_the_checkout(self):
        b = self.mkdir("bin")
        reg = os.path.join(self.tmp, "projects.toml")
        parent = os.path.dirname(REPO)
        with open(reg, "w") as f:
            f.write(f'[project.dev]\nroot = "{parent}"\n\n[project.other]\nroot = "{self.tmp}"\n')
        out = self.run_install(b, registry_path=reg)
        self.assertIn("WARNING", out)
        self.assertIn("'dev'", out)
        self.assertNotIn("'other'", out)
        with open(reg, "w") as f:
            f.write(f'[project.other]\nroot = "{self.tmp}"\n')
        self.assertNotIn("WARNING", self.run_install(b, registry_path=reg))

    def test_warns_when_a_grant_holds_the_interpreters_venv(self):
        """A venv's site-packages `.pth` files run even under -P -s."""
        b = self.mkdir("bin")
        venv = self.mkdir("grant", ".venv")
        self.write("grant/.venv/pyvenv.cfg", "home = /usr/bin\n")
        os.makedirs(os.path.join(venv, "bin"))
        python = os.path.join(venv, "bin", "python3")
        reg = os.path.join(self.tmp, "projects.toml")
        with open(reg, "w") as f:
            f.write(f'[project.dev]\nroot = "{os.path.join(self.tmp, "grant")}"\n')
        out = io.StringIO()
        install.install(b, REPO, out=out, path_env=b, registry_path=reg, python=python)
        self.assertIn(f"the interpreter {python}", out.getvalue())
        self.assertIn("'dev'", out.getvalue())
        out = io.StringIO()
        install.install(b, REPO, out=out, path_env=b, registry_path=reg)
        self.assertNotIn("the interpreter", out.getvalue())

    def test_a_host_run_without_safe_path_is_noted(self):
        from types import SimpleNamespace as F
        self.assertIn("-P -s", install.runtime_note(F(safe_path=0, no_user_site=1), {}))
        self.assertIn("-P -s", install.runtime_note(F(safe_path=1, no_user_site=0), {}))
        self.assertIsNone(install.runtime_note(F(safe_path=1, no_user_site=1), {}))
        self.assertIsNone(install.runtime_note(F(safe_path=0, no_user_site=0), {"AGENTBOX_SESSION": "s"}))
        b = self.mkdir("bin")
        self.run_install(b)
        p = subprocess.run([os.path.join(b, "ab"), "--help"], capture_output=True, text=True)
        self.assertNotIn("without `-P -s`", p.stderr)
        p = subprocess.run(["python3", "-m", "agentbox", "--help"], capture_output=True, text=True, cwd=REPO,
                           env={k: v for k, v in os.environ.items() if k != "AGENTBOX_SESSION"})
        self.assertIn("without `-P -s`", p.stderr)

    def test_refuses_inside_a_session(self):
        """`make install` writes into the user's ~/.local/bin: a host-only action. Inside an agentbox session
        that directory is a throwaway home, so an install there only looks like it worked."""
        b = self.mkdir("bin")
        os.environ["AGENTBOX_SESSION"] = "abt-s-1"
        with self.assertRaises(SystemExit) as cm:
            self.run_install(b)
        self.assertIn("host-only", str(cm.exception))
        self.assertIn("abt-s-1", str(cm.exception))
        self.assertEqual(os.listdir(b), [], "nothing written")

    def test_installs_a_working_launcher_and_alias(self):
        b = self.mkdir("bin")
        self.run_install(b)
        self.assertEqual(os.readlink(os.path.join(b, "ab")), "agentbox")
        p = subprocess.run([os.path.join(b, "ab"), "--help"], capture_output=True, text=True,
                           env=dict(os.environ, PYTHONPATH=""))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("agentbox", p.stdout)

    def test_refuses_someone_elses_ab(self):
        b = self.mkdir("bin")
        with open(os.path.join(b, "ab"), "w") as f:
            f.write('#!/bin/sh\nexec env PYTHONPATH="$HOME/repos/agentbox" python3 -m agentbox "$@"\n')
        with self.assertRaises(SystemExit) as cm:
            self.run_install(b)
        self.assertIn("not agentbox's launcher", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(b, "agentbox")), "nothing written")

    def test_refuses_an_ab_symlink_elsewhere(self):
        b = self.mkdir("bin")
        os.symlink("/usr/bin/ab", os.path.join(b, "ab"))
        with self.assertRaises(SystemExit):
            self.run_install(b)

    def test_reinstall_is_fine(self):
        b = self.mkdir("bin")
        self.run_install(b)
        self.run_install(b)
        self.assertTrue(install.ours(os.path.join(b, "ab"), b))

    def test_notes_another_ab_on_path(self):
        b, other = self.mkdir("bin"), self.mkdir("usrbin")
        with open(os.path.join(other, "ab"), "w") as f:
            f.write("#!/bin/sh\necho apachebench\n")
        os.chmod(os.path.join(other, "ab"), 0o755)
        out = self.run_install(b, path_env=f"{other}:{b}")
        self.assertIn("`ab` on PATH is", out)
        out = self.run_install(b, path_env=f"{b}:{other}")
        self.assertIn("shadows", out)
