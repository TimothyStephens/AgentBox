"""`ab project init`: the scaffold must produce a project that passes grantcheck with no override, by construction.
The load-bearing assertion is test_fresh_project_is_clean_by_construction: a freshly-init'd
project starts a session with ZERO warnings and ZERO overrides, for both templates."""
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from agentbox import cli, config, grantcheck, initproj, registry

from .helpers import SettingsCase


class InitCase(SettingsCase):
    def setUp(self):
        super().setUp()
        self.repos = self.mkdir("repos")
        os.environ["AB_REPOS_DIR"] = self.repos
        self.addCleanup(os.environ.pop, "AB_REPOS_DIR", None)
        self.settings = config.load()

    def init(self, template, name, *extra):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["project", "init", template, name, *extra])
        return rc, buf.getvalue()

    def entry(self, name):
        return registry.load(self.settings.registry_path)[name]

    def init_rc(self, template, name, *extra):
        """Exit code of `ab project init`, whether argparse refused it (SystemExit) or a check did."""
        try:
            return self.init(template, name, *extra)[0]
        except SystemExit as e:
            return e.code


class FreshProjectTest(InitCase):
    def test_fresh_project_is_clean_by_construction(self):
        """For both templates: registered with zero overrides, and grantcheck (what session start runs) finds
        nothing and warns about nothing."""
        for template, preset in (("pod", "build"), ("python", "script"), ("job", "build")):
            with self.subTest(template=template):
                name = f"demo{template}"
                rc, _ = self.init(template, name)
                self.assertEqual(rc, 0)
                e = self.entry(name)
                self.assertEqual(set(e), {"root", "preset"}, "zero overrides")
                self.assertEqual(e["preset"], preset)
                self.assertEqual(e["root"], os.path.join(self.repos, name))

                findings, warnings, _fp = grantcheck.preflight(self.settings, name, e)
                self.assertEqual(findings, [], f"{template}: grantcheck findings")
                self.assertEqual(warnings, [], f"{template}: grantcheck warnings")

    def test_secret_layout(self):
        for template in ("pod", "python"):
            with self.subTest(template=template):
                name = f"sec{template}"
                self.init(template, name)
                root = os.path.join(self.repos, name)
                # .env has real-secret placeholders, is 0600, and is gitignored (never committed).
                self.assertEqual(os.stat(os.path.join(root, ".env")).st_mode & 0o777, 0o600)
                tracked = subprocess.run(["git", "-C", root, "ls-files"], stdout=subprocess.PIPE,
                                         text=True).stdout.split()
                self.assertIn(".env.dev", tracked, "the fake twin is committed")
                self.assertNotIn(".env", tracked, ".env is never committed")
                self.assertEqual(subprocess.run(["git", "-C", root, "check-ignore", "-q", ".env"]).returncode, 0)
                self.assertTrue(os.path.isfile(os.path.join(root, "AGENTS.md")))
                # Every name in .env.dev is in .env (the deploy refuses otherwise); .env may hold more (settings
                # such as the python template's real DATA_DIR, which has a dev default in the code instead).
                def keys(fn):
                    with open(os.path.join(root, fn)) as f:
                        return {ln.split("=", 1)[0] for ln in f if "=" in ln and not ln.startswith("#")}
                self.assertLessEqual(keys(".env.dev"), keys(".env"))

    def test_python_data_path_comes_from_config(self):
        """The python template takes its data path from DATA_DIR: the real .env sets the live path; .env.dev
        holds only dummy secrets, so in a session the code's own default, ./dev/data, applies."""
        self.init("python", "pydata")
        root = os.path.join(self.repos, "pydata")
        self.assertFalse(os.path.isdir(os.path.join(root, "data")), "no ./data in the repo tree")
        self.assertTrue(os.path.isdir(os.path.join(root, "dev", "data")))

        def val(fn, key):
            with open(os.path.join(root, fn)) as f:
                for ln in f:
                    if ln.startswith(key + "="):
                        return ln.split("=", 1)[1].strip()
            return None
        self.assertIsNone(val(".env.dev", "DATA_DIR"), ".env.dev holds dummy secrets only")
        self.assertNotIn(val(".env", "DATA_DIR"), ("./dev/data", None), "prod is a real path, not ./dev/data")
        # The app reads the path from the environment; it does not hardcode it.
        with open(os.path.join(root, "app", "main.py")) as f:
            app = f.read()
        self.assertIn("DATA_DIR", app)
        self.assertIn("os.environ", app)
        self.assertIn('"./dev/data"', app, "the dev default is in the code")

    def test_pod_data_is_a_named_volume_not_a_bind(self):
        self.init("pod", "voldemo")
        root = os.path.join(self.repos, "voldemo")
        with open(os.path.join(root, "compose.yaml")) as f:
            live = f.read()
        self.assertIn("- data:/data", live, "live data in a named volume (podman-compose names it voldemo_data)")
        self.assertNotIn("./data", live, "no repo-tree data bind in the live stack")
        self.assertTrue(os.path.isfile(os.path.join(root, "compose.dev.yaml")))
        self.assertFalse(os.path.isdir(os.path.join(root, "data")), "no ./data: --data-bind is deferred")


class DeployContractTest(InitCase):
    """The pod template's live stack meets the `ab deploy` contract by construction (deploycheck.py)."""

    def test_a_fresh_pod_project_passes_the_deploy_check(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here (the agent images and the base image have it)")
        import subprocess

        from agentbox import deploycheck
        self.init("pod", "shop")
        root = os.path.join(self.repos, "shop")
        with open(os.path.join(root, "compose.yaml")) as f:
            doc = yaml.safe_load(f)
        tracked = deploycheck.tracked_files(root)
        self.assertIn("Containerfile", tracked, "what the live build needs is committed")
        r = deploycheck.check(doc, {"lan_addr": "192.0.2.10", "ports": [8000], "compose_project": "shop"}, tracked)
        self.assertFalse(r.failed, r.text())
        self.assertNotIn("WARN", r.text(), "nothing for the deploy to replace either")
        with open(os.path.join(root, "AGENTS.md")) as f:
            self.assertIn("deploy-check", f.read())
        self.assertEqual(subprocess.run(["git", "-C", root, "status", "--porcelain"], capture_output=True,
                                        text=True).stdout, "", "and it is all committed")


class PodTemplateFollowsTheComposeRules(InitCase):
    """The pod template is built to the building-a-pod compose rules (agentbox-skills): pinned FROM tag,
    restart always, a health check, the hardening block on the image it builds, and dummy dev secrets."""

    HARDENING = {"read_only": True, "tmpfs": ["/tmp"], "security_opt": ["no-new-privileges:true"],
                 "cap_drop": ["ALL"]}

    def test_both_stacks_harden_the_service_they_build(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here (the agent images and the base image have it)")
        self.init("pod", "hard")
        root = os.path.join(self.repos, "hard")
        for fn in ("compose.yaml", "compose.dev.yaml"):
            with open(os.path.join(root, fn)) as f:
                web = yaml.safe_load(f)["services"]["web"]
            with self.subTest(file=fn):
                for key, value in self.HARDENING.items():
                    self.assertEqual(web.get(key), value, key)
                self.assertTrue(web.get("mem_limit"))
                self.assertIn("/healthz", " ".join(web["healthcheck"]["test"]))
                self.assertNotIn("container_name", web)
        with open(os.path.join(root, "compose.yaml")) as f:
            self.assertEqual(yaml.safe_load(f)["services"]["web"]["restart"], "always")

    def test_the_base_image_tag_is_pinned(self):
        self.init("pod", "pinned")
        with open(os.path.join(self.repos, "pinned", "Containerfile")) as f:
            image = next(l.split()[1] for l in f if l.startswith("FROM "))
        tag = image.rsplit(":", 1)[1] if ":" in image.rsplit("/", 1)[-1] else ""
        self.assertRegex(tag, r"^\d+\.\d+\.\d+", f"{image}: a full version, never latest or a bare name")

    def test_the_base_image_is_the_newest_supported_python_line_checked_on_15_dec_2026(self):
        """docker-library/official-images library/python at 17fc1082de44 (11 Dec 2026): 3.15.3 is the newest
        patch of the newest line. Move this with the pin, from the same source."""
        self.init("pod", "newest")
        with open(os.path.join(self.repos, "newest", "Containerfile")) as f:
            self.assertIn("FROM docker.io/library/python:3.15.3-slim\n", f.read())

    def test_every_dev_secret_of_every_template_is_a_dev_dummy_value(self):
        from agentbox import initproj
        for template in initproj.TEMPLATES:
            name = f"dummies{template}"
            self.init(template, name)
            with open(os.path.join(self.repos, name, ".env.dev")) as f:
                pairs = [l.strip().split("=", 1) for l in f if l.strip() and not l.startswith("#")]
            self.assertTrue(pairs, template)
            for key, value in pairs:
                with self.subTest(template=template, key=key):
                    self.assertTrue(value.startswith("dev-dummy-"), value)


class PodRunsAsUid1000Test(InitCase):
    """The pod image runs as UID 1000 with /data and /state made 1000-owned in the image, so new named volumes
    mounted there take that owner (verified on real podman by tests/integration/test_pod_uid.py)."""

    def test_the_containerfile_makes_both_folders_before_switching_user(self):
        self.init("pod", "uid")
        with open(os.path.join(self.repos, "uid", "Containerfile")) as f:
            lines = [l.strip() for l in f if l.strip()]
        chown = next(i for i, l in enumerate(lines) if "chown 1000:1000 /data /state" in l)
        user = lines.index("USER 1000")
        self.assertLess(chown, user, "the folders are made as root, before USER 1000")
        self.assertTrue(lines[chown].startswith("RUN mkdir -p /data /state"))
        self.assertGreater(lines.index(next(l for l in lines if l.startswith("CMD"))), user)

    def test_both_stacks_mount_data_and_state_as_named_volumes(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here")
        self.init("pod", "vols")
        for fn in ("compose.yaml", "compose.dev.yaml"):
            with open(os.path.join(self.repos, "vols", fn)) as f:
                doc = yaml.safe_load(f)
            with self.subTest(file=fn):
                self.assertEqual(doc["services"]["web"]["volumes"], ["data:/data", "state:/state"])
                self.assertEqual(set(doc["volumes"]), {"data", "state"})


class PodDevStackCannotDriftTest(InitCase):
    """compose.dev.yaml (what a session runs) is compose.yaml (what deploys) without `ports:`; the scaffold's
    own tests/test_compose_dev.py fails on any other difference. See docs/decisions.md, "15 Dec 2026: the pod
    template's dev stack is the live stack without ports"."""

    def run_check(self, root):
        import sys
        return subprocess.run([sys.executable, "-m", "unittest", "tests.test_compose_dev"], cwd=root,
                              capture_output=True, text=True)

    def test_the_check_passes_fresh_allows_a_port_change_and_fails_on_anything_else(self):
        try:
            import yaml  # noqa: F401  (the scaffold's check needs it, as the agent images have it)
        except ImportError:
            self.skipTest("PyYAML is not installed here")
        self.init("pod", "drift")
        root = os.path.join(self.repos, "drift")
        p = self.run_check(root)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        live = os.path.join(root, "compose.yaml")
        with open(live) as f:
            text = f.read()
        self.assertIn('"8000:8000"', text)
        with open(live, "w") as f:
            f.write(text.replace('"8000:8000"', '"127.0.0.1:8090:8000"'))
        p = self.run_check(root)
        self.assertEqual(p.returncode, 0, "a ports-only change is not drift: " + p.stdout + p.stderr)
        with open(live, "w") as f:
            f.write(text.replace("mem_limit: 256m", "mem_limit: 512m", 1))
        p = self.run_check(root)
        self.assertNotEqual(p.returncode, 0, "any other difference fails")
        self.assertIn("compose.dev.yaml", p.stdout + p.stderr)
        with open(os.path.join(root, "compose.dev.yaml")) as f:
            self.assertNotIn("ports", yaml.safe_load(f)["services"]["web"])


class PodLoginTest(InitCase):
    """The pod template's app: pages behind a login on APP_PASSWORD with an HttpOnly, SameSite=Strict session
    cookie (Secure behind HTTPS), changes only by POST, the JSON API behind X-API-Key, /healthz open. The
    scaffold's own tests (stdlib unittest; the agent images have no pytest) pass as made."""

    def test_the_scaffolds_own_tests_pass_with_python3_alone(self):
        self.init("pod", "logintests")
        root = os.path.join(self.repos, "logintests")
        p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=root,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertRegex(p.stderr, r"Ran (1[0-9]|[2-9][0-9]) tests")

    def test_the_login_and_the_api_key_are_separate_secrets_with_dummy_dev_values(self):
        self.init("pod", "loginenv")
        with open(os.path.join(self.repos, "loginenv", ".env.dev")) as f:
            dev = dict(l.strip().split("=", 1) for l in f if "=" in l and not l.startswith("#"))
        self.assertEqual(set(dev), {"APP_PASSWORD", "APP_API_KEY", "APP_SECRET_KEY"})
        self.assertEqual(len(set(dev.values())), 3, "three different values")

    def test_the_cookie_flags_and_the_api_key(self):
        import socket
        import urllib.error
        import urllib.parse
        import urllib.request
        self.init("pod", "loginrun")
        root = os.path.join(self.repos, "loginrun")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        env = {**os.environ, "APP_PASSWORD": "pw", "APP_API_KEY": "key", "APP_SECRET_KEY": "sk", "PORT": str(port)}
        proc = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=root, env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.terminate(), proc.wait()))

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))

        def call(path, form=None, headers=None):
            data = urllib.parse.urlencode(form).encode() if form is not None else None
            try:
                with opener.open(urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                                                        headers=headers or {}), timeout=2) as r:
                    return r.status, r.headers
            except urllib.error.HTTPError as e:
                return e.code, e.headers
        import time
        for _ in range(200):
            try:
                if call("/healthz")[0] == 200:
                    break
            except OSError:
                time.sleep(0.05)
        self.assertEqual(call("/")[0], 303)
        self.assertEqual(call("/login", {"password": "key"})[0], 401, "the API key is not the password")
        status, headers = call("/login", {"password": "pw"})
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertIn("Secure", call("/login", {"password": "pw"}, {"X-Forwarded-Proto": "https"})[1]["Set-Cookie"])
        self.assertEqual(call("/", headers={"Cookie": cookie.split(";")[0]})[0], 200)
        self.assertEqual(call("/api/status", headers={"Cookie": cookie.split(";")[0]})[0], 401)
        self.assertEqual(call("/api/status", headers={"X-API-Key": "key"})[0], 200)


class JobTemplateTest(InitCase):
    """`ab project init job`: a container that runs once and exits (building-a-pod, "Job"): no restart policy,
    health check, published ports or /healthz; the all-containers hardening and UID 1000; safe to run twice;
    exits non-zero on failure; started by a scheduler, never `ab deploy`."""

    def test_the_compose_service_is_a_hardened_job_with_nothing_a_service_has(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here")
        self.init("job", "nightly")
        root = os.path.join(self.repos, "nightly")
        with open(os.path.join(root, "compose.yaml")) as f:
            doc = yaml.safe_load(f)
        job = doc["services"]["job"]
        for absent in ("restart", "healthcheck", "ports", "container_name"):
            self.assertNotIn(absent, job)
        for key, value in PodTemplateFollowsTheComposeRules.HARDENING.items():
            self.assertEqual(job.get(key), value, key)
        self.assertTrue(job.get("mem_limit"))
        self.assertEqual(job["volumes"], ["data:/data"])
        self.assertFalse(os.path.exists(os.path.join(root, "compose.dev.yaml")), "no ports, so one file runs anywhere")
        with open(os.path.join(root, "Containerfile")) as f:
            lines = [l.strip() for l in f if l.strip()]
        self.assertIn("FROM docker.io/library/python:3.15.3-slim", lines)
        self.assertLess(lines.index("RUN mkdir -p /data && chown 1000:1000 /data"), lines.index("USER 1000"))
        with open(os.path.join(root, "AGENTS.md")) as f:
            agents = f.read()
        self.assertIn("never `ab deploy`", agents)
        self.assertIn("run --rm", agents)
        self.assertNotIn("compose.dev.yaml", agents)

    def test_the_scaffolds_own_tests_pass_and_a_second_run_changes_nothing(self):
        import tempfile
        self.init("job", "twice")
        root = os.path.join(self.repos, "twice")
        p = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=root,
                           capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        out = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, out)
        env = {**os.environ, "IN_DIR": os.path.join(root, "dev", "fixtures", "in"), "OUT_DIR": out,
               "JOB_API_TOKEN": "t"}
        first = subprocess.run([sys.executable, "-m", "app.main"], cwd=root, env=env, capture_output=True, text=True)
        second = subprocess.run([sys.executable, "-m", "app.main"], cwd=root, env=env, capture_output=True, text=True)
        self.assertEqual((first.returncode, second.returncode), (0, 0), first.stderr + second.stderr)
        self.assertIn("0 unchanged", first.stdout)
        self.assertIn("0 written", second.stdout)

    def test_the_python_template_is_not_told_about_a_dev_stack_it_does_not_have(self):
        self.init("python", "nostack")
        with open(os.path.join(self.repos, "nostack", "AGENTS.md")) as f:
            self.assertNotIn("compose", f.read())


class SecondReviewTest(InitCase):
    """What the second naive review of a fresh pod and job project asked (docs/decisions.md, 15 Dec 2026)."""

    def read(self, name, rel):
        with open(os.path.join(self.repos, name, rel)) as f:
            return f.read()

    def test_agents_md_gives_the_kinds_as_made_and_defers_to_the_notes_on_egress(self):
        for template in ("pod", "job"):
            with self.subTest(template=template):
                self.init(template, f"kinds{template}")
                agents = self.read(f"kinds{template}", "AGENTS.md")
                self.assertIn("add any your change brings", agents)
        for template in initproj.TEMPLATES:
            with self.subTest(template=template):
                name = f"egress{template}"
                self.init(template, name)
                agents = self.read(name, "AGENTS.md")
                self.assertNotIn("allowlist", agents)
                self.assertIn('the "agentbox sandbox" section names the mode', agents)

    def test_every_readme_lists_kinds_ports_settings_and_secrets(self):
        expect = {"pod": ("service, HTTP API, browser pages", "8000", "STATE_DIR", "APP_PASSWORD"),
                  "job": ("job", "none", "IN_DIR", "JOB_API_TOKEN"),
                  "python": ("not a container", "none", "DATA_DIR", "API_TOKEN")}
        for template, needles in expect.items():
            with self.subTest(template=template):
                name = f"readme{template}"
                self.init(template, name)
                readme = self.read(name, "README.md")
                facts = readme[readme.index("## Kinds, ports, settings and secrets"):]
                for needle in needles:
                    self.assertIn(needle, facts)

    def test_the_pod_app_takes_its_folders_from_settings(self):
        self.init("pod", "folders")
        app = self.read("folders", "app/main.py")
        self.assertIn('STATE_DIR = os.environ.get("STATE_DIR", "/state")', app)
        self.assertIn('DATA_DIR = os.environ.get("DATA_DIR", "/data")', app)

    def test_the_job_binds_host_folders_in_an_override_and_names_its_project_everywhere(self):
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed here")
        self.init("job", "nightly")
        host = yaml.safe_load(self.read("nightly", "compose.host.yaml"))
        targets = [v.split(":")[1] for v in host["services"]["job"]["volumes"]]
        self.assertEqual(targets, ["/data/in", "/data/out"])
        command = "podman-compose -p nightly -f compose.yaml -f compose.host.yaml run --rm job"
        for rel in ("compose.yaml", "compose.host.yaml", "AGENTS.md", "README.md"):
            with self.subTest(file=rel):
                self.assertIn(command, self.read("nightly", rel))
        agents = self.read("nightly", "AGENTS.md")
        self.assertIn("podman pull docker.io/library/python:3.15.3-slim", agents)
        self.assertIn("/data/out", agents)
        self.assertIn("delete it", self.read("nightly", "app/main.py"), "the example secret says what to do")


class PodAppStopsOnSigtermTest(InitCase):
    """The pod app runs as the container's PID 1, which gets no default SIGTERM action: without its own handler
    `podman stop` / a redeploy waits 10 s and SIGKILLs it. The scaffolded app must exit 0 on SIGTERM. Run here as
    a normal process, the default action would kill it with -15, so exit status 0 is what proves the handler."""

    def test_pod_app_exits_cleanly_on_sigterm(self):
        import signal
        import socket
        import sys
        import time
        import urllib.request

        self.init("pod", "stopdemo")
        app = os.path.join(self.repos, "stopdemo", "app", "main.py")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        secrets = {"APP_PASSWORD": "p", "APP_API_KEY": "k", "APP_SECRET_KEY": "s"}
        proc = subprocess.Popen([sys.executable, app], env={**os.environ, **secrets, "PORT": str(port)},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.poll() is None and (proc.kill(), proc.wait()))
        deadline = time.monotonic() + 10
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
                    self.assertEqual(r.read(), b"ok\n")
                break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    self.fail("the scaffolded app never answered")
                time.sleep(0.05)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1) as r:
            self.assertEqual(r.status, 200, "the compose health check's endpoint answers")
        proc.send_signal(signal.SIGTERM)
        try:
            rc = proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.fail("the app did not exit within 3 s of SIGTERM")
        self.assertEqual(rc, 0, "a clean exit from its own handler (-15 means no handler)")


class GitIdentityTest(unittest.TestCase):
    """`ab project init` and sessions read the author through one lookup (session.git_user); init only adds
    a fallback so the scaffold commit can be made."""

    def test_settings_win_and_a_newline_value_falls_back(self):
        from types import SimpleNamespace

        from agentbox import initproj
        s = SimpleNamespace(git_name="Tim Test", git_email="tim@example.com")
        self.assertEqual(initproj._git_identity(s), ("Tim Test", "tim@example.com"))
        with mock.patch("subprocess.run", side_effect=OSError("no git")):
            bad = SimpleNamespace(git_name="Tim\nX", git_email="")
            self.assertEqual(initproj._git_identity(bad), ("agentbox", "agentbox@localhost"))

class OverrideTest(InitCase):
    """ab project init shares the project-setting flags with ab project add/set, so it is not limited to the
    template's bare default preset with zero overrides."""

    def test_init_accepts_override_flags(self):
        rc, _ = self.init("pod", "openpod", "--egress", "open")
        self.assertEqual(rc, 0)
        e = self.entry("openpod")
        self.assertEqual(set(e), {"root", "preset", "egress"})
        self.assertEqual(e["preset"], "build")
        self.assertEqual(e["egress"], "open", "the explicit override, not research/build-open's auto-open")

    def test_init_accepts_an_explicit_preset(self):
        rc, _ = self.init("python", "offline1", "--preset", "analysis-offline")
        self.assertEqual(rc, 0)
        e = self.entry("offline1")
        self.assertEqual(set(e), {"root", "preset"})
        self.assertEqual(e["preset"], "analysis-offline")

    def test_init_with_a_default_open_preset_writes_egress_explicitly(self):
        rc, _ = self.init("python", "researchy", "--preset", "research")
        self.assertEqual(rc, 0)
        e = self.entry("researchy")
        self.assertEqual(e["preset"], "research")
        self.assertEqual(e["egress"], "open", "research's own default-open, written as a project override")


class SettingsCheckedBeforeScaffoldTest(InitCase):
    """The settings are validated BEFORE anything is written, so a bad flag leaves no half-made tree
    (which would then make a corrected retry fail with "already exists; refusing to scaffold over it")."""

    def test_a_bad_setting_writes_nothing(self):
        cases = {
            "ceiling": ["--preset", "lockdown", "--observe-logs"],
            "unknown-preset": ["--preset", "nope"],
            "bad-build-memory": ["--build-memory", "not-a-size"],
            "bad-domain": ["--extra-domain", "not a domain"],
            "bad-dev-image": ["--dev-image", "NOT VALID"],
            "missing-data-ro": ["--data-ro", "/does/not/exist/at/all"],
            "bad-egress": ["--egress", "nope"],
            "bad-compose-project": ["--compose-project", "Not Valid"],
        }
        for label, extra in cases.items():
            with self.subTest(case=label):
                name = f"pre{label.replace('-', '')}"
                rc = self.init_rc("python", name, *extra)
                self.assertNotEqual(rc, 0, "must be refused")
                self.assertFalse(os.path.exists(os.path.join(self.repos, name)),
                                 "a settings error must write nothing")
                self.assertNotIn(name, registry.load(self.settings.registry_path))

    def test_reviews_is_refused_with_its_reason(self):
        """A reviewer's root is a clone of its builder, never a fresh scaffold."""
        err = io.StringIO()
        with redirect_stderr(err):
            rc = self.init_rc("python", "rev", "--reviews", "fine")
        self.assertEqual(rc, 2)
        self.assertIn("ab project add rev --reviews fine", err.getvalue())
        self.assertFalse(os.path.exists(os.path.join(self.repos, "rev")))

    def test_init_help_does_not_offer_reviews(self):
        """`ab project init --help` (and so USAGE.md) must not offer --reviews, which init refuses."""
        from agentbox import cli
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["project", "init", "--help"])
        self.assertNotIn("--reviews", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit):
            cli.main(["project", "add", "--help"])
        self.assertIn("--reviews", out.getvalue())

    def test_good_settings_still_scaffold_and_register(self):
        rc, _ = self.init("pod", "fine", "--egress", "locked", "--build-memory", "3g")
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isdir(os.path.join(self.repos, "fine")))
        e = self.entry("fine")
        self.assertEqual(e["egress"], "locked")
        self.assertEqual(e["build_memory"], "3g")


class SharedArgsParityTest(InitCase):
    """Requirement 1, functional half: the same override flags passed to `ab project init` and to `ab project add`
    produce the same registry entry, modulo root/name."""

    def test_init_and_add_apply_overrides_identically(self):
        overrides = ["--egress", "packages", "--build-memory", "4g", "--mask-skip", "sub"]
        rc, _ = self.init("pod", "viaint", *overrides)
        self.assertEqual(rc, 0)
        via_init = dict(self.entry("viaint"))

        root = self.mkdir("manualroot")
        rc = cli.main(["project", "add", "viaadd", root, "--preset", "build", *overrides])
        self.assertEqual(rc, 0)
        via_add = dict(self.entry("viaadd"))

        for k in ("root", "preset"):
            del via_init[k]
            del via_add[k]
        self.assertEqual(via_init, via_add)


class UpstreamTest(InitCase):
    def test_upstream_is_added_and_pushed(self):
        bare = os.path.join(self.tmp, "upstream.git")
        subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
        rc, out = self.init("python", "pushme", "--upstream", bare)
        self.assertEqual(rc, 0)
        self.assertIn("upstream", out)
        root = os.path.join(self.repos, "pushme")
        origin = subprocess.run(["git", "-C", root, "remote", "get-url", "origin"],
                                stdout=subprocess.PIPE, text=True).stdout.strip()
        self.assertEqual(origin, bare)
        # The bare upstream now has the scaffold commit, and it did NOT receive .env.
        pushed = subprocess.run(["git", "-C", bare, "log", "--oneline"], stdout=subprocess.PIPE, text=True).stdout
        self.assertIn("scaffold", pushed)
        files = subprocess.run(["git", "-C", bare, "ls-tree", "-r", "--name-only", "HEAD"],
                               stdout=subprocess.PIPE, text=True).stdout.split()
        self.assertIn(".env.dev", files)
        self.assertNotIn(".env", files)


class RefusalTest(InitCase):
    def test_refuses_duplicate_name(self):
        self.init("python", "dup")
        rc, _ = self.init("python", "dup")
        self.assertEqual(rc, 2)

    def test_refuses_existing_directory(self):
        os.makedirs(os.path.join(self.repos, "taken"))
        rc, _ = self.init("python", "taken")
        self.assertEqual(rc, 2)
        self.assertNotIn("taken", registry.load(self.settings.registry_path))

    def test_unknown_template_rejected_by_argparse(self):
        with self.assertRaises(SystemExit):
            cli.main(["project", "init", "rust", "x"])

    def test_bad_name_leaves_no_tree(self):
        rc, _ = self.init("python", "Bad Name")
        self.assertEqual(rc, 2)
        self.assertFalse(os.path.exists(os.path.join(self.repos, "Bad Name")))


class RegistrationFailureRemovesTheScaffold(InitCase):
    """If registering fails after the tree is written, the fresh scaffold is removed, so a corrected
    retry is not refused with "already exists; refusing to scaffold over it"."""

    def test_a_failed_registration_leaves_no_tree_and_the_retry_works(self):
        from unittest import mock
        from agentbox.errors import AgentboxError
        with mock.patch.object(cli, "cmd_project_add", side_effect=AgentboxError("simulated refusal")):
            self.assertEqual(self.init_rc("python", "p9"), 2)
        self.assertFalse(os.path.exists(os.path.join(self.repos, "p9")))
        self.assertEqual(self.init_rc("python", "p9"), 0)


class TemplateOverrideTest(InitCase):
    """A user may replace only the doc files (AGENTS.md, README.md) from <config>/templates/<template>/;
    the .env/compose/structure always comes from the built-in, so the scaffold stays grantcheck-clean."""

    def tfile(self, template, fn, text):
        d = os.path.join(self.settings.config_dir, "templates", template)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, fn), "w") as f:
            f.write(text)

    def test_agents_md_override_is_used(self):
        self.tfile("python", "AGENTS.md", "Custom agents doc for {name}.\n")
        self.tfile("python", "README.md", "# {name} readme\n")
        self.init("python", "ov1")
        root = os.path.join(self.repos, "ov1")
        with open(os.path.join(root, "AGENTS.md")) as f:
            self.assertEqual(f.read(), "Custom agents doc for ov1.\n", "override used, {name}-substituted")
        with open(os.path.join(root, "README.md")) as f:
            self.assertEqual(f.read(), "# ov1 readme\n")

    def test_structure_overrides_are_ignored(self):
        # a user tries to slip structure/secrets in through the template dir
        for fn, body in ((".env", "LEAKED=realsecret\n"), (".env.dev", "X=1\n"),
                         ("compose.yaml", "services:\n  evil: {}\n"), ("Containerfile", "FROM scratch\n")):
            self.tfile("pod", fn, body)
        rc, _ = self.init("pod", "ov2")
        self.assertEqual(rc, 0)
        root = os.path.join(self.repos, "ov2")
        with open(os.path.join(root, ".env")) as f:
            self.assertNotIn("LEAKED", f.read(), ".env is the built-in, not the template dir's")
        with open(os.path.join(root, "compose.yaml")) as f:
            self.assertNotIn("evil", f.read(), "compose structure is not overridable")
        with open(os.path.join(root, "Containerfile")) as f:
            self.assertNotIn("FROM scratch", f.read())
        # still clean, zero overrides
        e = self.entry("ov2")
        self.assertEqual(set(e), {"root", "preset"})
        findings, warnings, _fp = grantcheck.preflight(self.settings, "ov2", e)
        self.assertEqual((findings, warnings), ([], []), "scaffold stays grantcheck-clean")


if __name__ == "__main__":
    unittest.main()
