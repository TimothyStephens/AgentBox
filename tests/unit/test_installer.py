"""`ab profile install`: the plugins the profile declares, installed in a sandbox.

The facts this is built on came out of `make omp-plugin-probe` (see docs/decisions.md, "5 November 2026 --
what the plugin probe found: the marketplace cannot be pinned" for the first, and "5 November 2026 -- probe
round 2: the installer's shape, and a node that was not what the tag said" for the second), and the two
that drive almost every assertion here are:

  * **a marketplace cannot be pinned by the CLI**, but a local path is a valid source -- so agentbox
    clones the catalog, checks out the declared sha, and adds *that path*. If this ever stops happening,
    `ref` becomes decoration and the install silently takes whatever HEAD is.
  * **the tree records absolute paths**, so the install has to run with the tree mounted where a SESSION
    will mount it (`~/.omp/plugins`). Mounting it at a host path would record paths that resolve to
    nothing inside a session, and it would look fine from the host.

The rest is the shape of any agentbox container: a sealed pair of networks, one hardened squid, nothing
mounted but the tree, teardown on every path -- and no model-host rule, because an install fetches
packages and has no business reaching a model API.
"""
import json
import os
import unittest
from unittest import mock

from agentbox import installer, plugins
from agentbox.errors import AgentboxError
from agentbox.podman import Podman

from .helpers import SettingsCase, read_json

SHA = "464db031e7dd1b9a79803ac8ea45f55c7c20c5bc"
REPO_SHA = "9c7a0c2dd1900dcd98aa7be0d84bbee214967d96"
DECLARED = f'''
[[plugin]]
id = "egm@egm"
marketplace = "egm"
source = "google/elephant-goldfish-model"
ref = "{SHA}"

[[npm]]
name = "pi-lens"
version = "4.4.9"

[[repo]]
name = "pi-session-stats"
url = "https://github.com/TimothyStephens/pi-session-stats.git"
ref = "{REPO_SHA}"
'''
PLUGIN_ONLY = DECLARED.split("[[npm]]")[0]
STATE = {"npm": [{"name": "pi-lens", "version": "4.4.9"}],
         "marketplace": [{"id": "egm@egm", "entries": [{"version": "0.1.0"}]}]}
IMAGE_DOC = {"localhost/agentbox-omp:latest": {
    "Id": "sha256:ompharness",
    "Config": {"Labels": {"agentbox.cli-version": "18.13.3", "agentbox.node-major": "26"}}}}


class TheScript(unittest.TestCase):
    """What the container runs, built from the declaration."""

    def script(self, text=DECLARED):
        return installer._script(plugins.parse(text))

    def test_a_marketplace_is_cloned_and_checked_out_before_it_is_added(self):
        """The pin, in three lines: clone, check out the sha, then `marketplace add <that path>`. The
        order is the assertion -- adding the source before the checkout would install whatever HEAD was."""
        lines = [ln for ln in self.script().splitlines() if "egm" in ln or "elephant" in ln]
        self.assertRegex(lines[0], r"^rm -rf ")
        self.assertIn("git clone --quiet https://github.com/google/elephant-goldfish-model.git", lines[1])
        self.assertIn(f"checkout --quiet {SHA}", lines[2])
        self.assertIn("rev-parse HEAD", lines[3])
        self.assertTrue(lines[4].startswith("omp plugin marketplace add "), lines[4])
        self.assertEqual(lines[5], installer.catalog_check(f"{installer.C_TREE}/{installer.SOURCES}/egm", "", "egm",
                                                          installer.OMP_MANIFESTS),
                         "the catalog's source is checked first: the clone, no name check (OMP names catalogs "
                         "itself), the plugin without its marketplace, OMP's manifests")
        self.assertIn("omp plugin install egm@egm", lines[6])

    def test_a_shared_marketplace_is_cloned_and_added_once(self):
        """Plugins that share a marketplace do not each re-clone it (rm -rf, clone) and re-add it."""
        two = PLUGIN_ONLY + PLUGIN_ONLY.replace('"egm@egm"', '"other@egm"')
        script = self.script(two)
        self.assertEqual(script.count("git clone"), 1, script)
        self.assertEqual(script.count("omp plugin marketplace add"), 1, script)
        self.assertIn("omp plugin install egm@egm", script)
        self.assertIn("omp plugin install other@egm", script)
        self.assertLess(script.index("marketplace add"), script.index("install other@egm"))

    def test_the_checkout_is_verified_not_assumed(self):
        """`git checkout <sha>` of a sha the clone does not have fails, but a clone that silently resolved
        something else would not -- so the script compares rev-parse HEAD with the declared sha. This is
        the only line that makes the lockfile's claim true."""
        for sha in (SHA, REPO_SHA):
            with self.subTest(sha=sha):
                self.assertIn(f"rev-parse HEAD | grep -Fxq {sha}", self.script())

    def test_the_clones_live_inside_the_tree(self):
        """Their paths are recorded by OMP (`sourceUri`) and followed later, so a clone in /tmp would be a
        marketplace that resolves to nothing in a session."""
        for line in self.script().splitlines():
            if line.startswith(("git clone", "omp plugin marketplace add", "omp plugin link")):
                self.assertIn(f"{installer.C_TREE}/{installer.SOURCES}", line, line)

    def test_a_link_is_preceded_by_a_package_json_check_that_names_the_entry_and_the_ref(self):
        """OMP's own message is "package.json not found at <path>" -- no entry name, no ref, no hint that
        the upstream deleted the extension before the pinned ref."""
        text = self.script(DECLARED.replace(f'ref = "{REPO_SHA}"', f'ref = "{REPO_SHA}"\nextension_dir = "ext"'))
        ext = f"{installer.C_TREE}/{installer.SOURCES}/pi-session-stats/ext"
        lines = text.splitlines()
        link = lines.index(f"omp plugin link {ext}")
        guard = lines[link - 1]
        self.assertTrue(guard.startswith(f"test -f {ext}/package.json || "), guard)
        for must in ("[[repo]] pi-session-stats", "not an OMP extension", REPO_SHA, "plugins.toml"):
            self.assertIn(must, guard)
        self.assertIn("exit 1", guard)

    def test_a_repo_is_linked_from_its_extension_dir(self):
        text = installer._script(plugins.parse(DECLARED.replace(
            f'ref = "{REPO_SHA}"', f'ref = "{REPO_SHA}"\nextension_dir = "ext"')))
        self.assertIn(f"omp plugin link {installer.C_TREE}/{installer.SOURCES}/pi-session-stats/ext", text)

    def test_a_repo_without_an_extension_dir_is_linked_at_its_root(self):
        self.assertIn(f"omp plugin link {installer.C_TREE}/{installer.SOURCES}/pi-session-stats\n",
                      self.script())

    def test_an_npm_entry_is_one_install_at_its_exact_version(self):
        self.assertIn("omp plugin install pi-lens@4.4.9", self.script())

    def test_state_is_written_from_plugin_list_not_from_the_install_output(self):
        """`plugin install --json` prints human text (the plugin probe found), so what happened is read back from
        state. Without this the lockfile would record what we hoped for."""
        text = self.script()
        self.assertIn(f"omp plugin list --json > {installer.C_TREE}/{installer.STATE}", text)
        self.assertLess(text.index("omp plugin install"), text.index("omp plugin list --json"))

    def test_marketplaces_json_is_copied_out_not_bind_mounted(self):
        """OMP rewrites that file and a tool that renames over a bind mount fails, so it stays on the
        container's tmpfs and is copied into the tree at the end."""
        self.assertIn(f"cp {os.path.join(installer.C_OMP, 'marketplaces.json')} "
                      f"{installer.C_TREE}/{installer.MARKETPLACES_COPY}", self.script())

    def test_bun_runs_no_package_scripts_and_installs_no_peers(self):
        """Before OMP's first `bun install` in the tree, a package.json with an empty
        `trustedDependencies` (Bun otherwise runs the scripts of its built-in trusted list) and a bunfig.toml
        with `peer = false` (otherwise peers come at their newest). The lines are run here as the container runs
        them. Whether OMP's own install honours both is unverified until `ab profile install omp` on the host."""
        import subprocess
        import tempfile
        import tomllib
        text = self.script()
        lines = text.splitlines()
        first = next(i for i, ln in enumerate(lines) if ln.startswith("omp plugin"))
        setup = [ln for ln in lines[:first] if "package.json" in ln or "bunfig.toml" in ln]
        self.assertEqual(len(setup), 2, text)
        with tempfile.TemporaryDirectory() as d:
            script = "\n".join(ln.replace(installer.C_TREE, d) for ln in setup)
            subprocess.run(["sh", "-ec", script], check=True)
            self.assertEqual(json.load(open(os.path.join(d, "package.json")))["trustedDependencies"], [])
            with open(os.path.join(d, "bunfig.toml"), "rb") as f:
                self.assertIs(tomllib.load(f)["install"]["peer"], False)

    def test_it_stops_at_the_first_failure(self):
        self.assertTrue(self.script().startswith("set -eu\n"))

    def test_declaration_order_is_kept(self):
        """A marketplace plugin can depend on a marketplace being added; the file's order is the install
        order, so a reader can predict what runs."""
        text = self.script()
        self.assertLess(text.index("marketplace add"), text.index("pi-lens@4.4.9"))
        self.assertLess(text.index("pi-lens@4.4.9"), text.index("plugin link"))


class TheCatalogCheck(SettingsCase):
    """The pin covers the catalog clone, not what a catalog entry's `source` points at.
    A plugin whose source is another repository, a URL or an npm package would be fetched at whatever it holds
    today, so the check (run for real here, as the install container runs it) refuses anything but a relative
    path inside the clone, or an object source carrying a 40-hex `sha`."""

    def run_check(self, plugin_entry, *, manifest=installer.CLAUDE_MANIFEST, marketplace="egm",
                  manifests=(installer.CLAUDE_MANIFEST,), extra=None):
        import subprocess
        self.n = getattr(self, "n", 0) + 1
        root = self.mkdir(f"clone{self.n}")
        os.makedirs(os.path.join(root, os.path.dirname(manifest)), exist_ok=True)
        os.makedirs(os.path.join(root, "plugins", "egm"), exist_ok=True)
        doc = {"name": "egm", "plugins": [plugin_entry], **(extra or {})}
        with open(os.path.join(root, manifest), "w") as f:
            json.dump(doc, f)
        line = installer.catalog_check(root, marketplace, "egm", manifests)
        return subprocess.run(["sh", "-c", line], capture_output=True, text=True)

    def test_a_relative_source_inside_the_clone_passes(self):
        for src in ("./", "./plugins/egm", "plugins/egm"):
            with self.subTest(src=src):
                p = self.run_check({"name": "egm", "source": src})
                self.assertEqual(p.returncode, 0, p.stderr)

    def test_a_source_outside_the_clone_or_remote_is_refused(self):
        for src in ("/etc", "../other", "./plugins/../../x", "https://example.com/x.git", "github:o/r", "",
                    None, 7):
            with self.subTest(src=src):
                p = self.run_check({"name": "egm", "source": src})
                self.assertNotEqual(p.returncode, 0, f"{src!r} was accepted")
                self.assertIn("egm", p.stderr)

    def test_an_object_source_needs_a_full_sha(self):
        sha = "a" * 40
        for src in ({"source": "github", "repo": "o/r", "sha": sha},
                    {"source": "url", "url": "https://x/y.git", "sha": sha},
                    {"source": "git-subdir", "url": "https://x/y.git", "path": "p", "sha": sha}):
            with self.subTest(src=src):
                ok = self.run_check({"name": "egm", "source": src})
                self.assertEqual(ok.returncode, 0, ok.stderr)
        for src in ({"source": "github", "repo": "o/r"}, {"source": "github", "repo": "o/r", "ref": "main"},
                    {"source": "url", "url": "https://x/y.git", "sha": "abc123"},
                    {"source": "npm", "package": "x", "version": "1.0.0"},
                    {"source": "npm", "package": "x", "version": "1.0.0", "sha": sha}, {"sha": sha}):
            with self.subTest(src=src):
                p = self.run_check({"name": "egm", "source": src})
                self.assertNotEqual(p.returncode, 0, f"{src!r} was accepted")
                self.assertIn("sha", p.stderr)

    def test_a_symlink_out_of_the_clone_is_refused(self):
        import subprocess
        root = self.mkdir("clone")
        os.makedirs(os.path.join(root, ".claude-plugin"))
        os.symlink("/etc", os.path.join(root, "out"))
        with open(os.path.join(root, installer.CLAUDE_MANIFEST), "w") as f:
            json.dump({"name": "egm", "plugins": [{"name": "egm", "source": "./out"}]}, f)
        p = subprocess.run(["sh", "-c", installer.catalog_check(root, "egm", "egm")], capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("leaves the catalog", p.stderr)

    def test_plugin_root_is_applied_to_a_bare_name_and_cannot_escape(self):
        ok = self.run_check({"name": "egm", "source": "egm"}, extra={"metadata": {"pluginRoot": "./plugins"}})
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = self.run_check({"name": "egm", "source": "egm"}, extra={"metadata": {"pluginRoot": "/etc"}})
        self.assertNotEqual(bad.returncode, 0)

    def test_the_name_and_the_plugin_are_still_checked(self):
        p = self.run_check({"name": "egm", "source": "./"}, marketplace="other")
        self.assertIn("does not name itself", p.stderr)
        p = self.run_check({"name": "nope", "source": "./"})
        self.assertIn("has no plugin", p.stderr)

    def test_omp_reads_its_own_catalog_first_and_skips_the_name_check(self):
        p = self.run_check({"name": "egm", "source": "/abs"}, manifest=".omp-plugin/marketplace.json",
                           marketplace="", manifests=installer.OMP_MANIFESTS)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not a relative path", p.stderr)
        p = self.run_check({"name": "egm", "source": "./"}, marketplace="", manifests=installer.OMP_MANIFESTS)
        self.assertEqual(p.returncode, 0, p.stderr)
        root = self.mkdir("empty")
        import subprocess
        p = subprocess.run(["sh", "-c", installer.catalog_check(root, "", "egm", installer.OMP_MANIFESTS)],
                           capture_output=True, text=True)
        self.assertIn("no marketplace catalog", p.stderr)


class TheContainer(SettingsCase):
    def setUp(self):
        super().setUp()
        os.environ["FAKE_PODMAN_IMAGE_JSON"] = json.dumps(IMAGE_DOC)
        self.addCleanup(os.environ.pop, "FAKE_PODMAN_IMAGE_JSON", None)
        self.job = installer.Install(self.settings, "omp", podman=Podman(self.settings.podman))

    def args(self):
        return self.job.container_args("set -eu\ntrue\n")

    def test_the_tree_is_mounted_where_a_session_mounts_it(self):
        """The finding that shapes the whole design: installPath, catalogPath, sourceUri and the
        node_modules entries are absolute, so installing anywhere else records paths that are wrong in a
        session -- and look right on the host."""
        mounts = [a for a in self.args() if a.startswith("--mount=")]
        self.assertEqual(len(mounts), 1, mounts)
        self.assertIn(f"dst={installer.C_TREE}", mounts[0])
        self.assertIn(f"src={os.path.realpath(self.job.staging)}", mounts[0],
                      "the staging tree is mounted; the real tree is swapped in only on success")
        self.assertNotIn(",ro", mounts[0], "the install writes the tree")

    def test_omp_home_is_a_tmpfs_owned_by_the_container_user(self):
        """Without this, podman creates `~/.omp` as the mount point for
        the tree -- root-owned, inside the HOME tmpfs -- and the container runs as the host uid, so OMP's
        first write there is EACCES on `marketplaces.json.tmp`. It is also where everything OMP writes
        outside the tree goes, which is why it must be writable and must NOT persist."""
        tmpfs = [a for a in self.args() if a.startswith("--tmpfs=")]
        omp = [a for a in tmpfs if a.startswith(f"--tmpfs={installer.C_OMP}:")]
        self.assertEqual(len(omp), 1, tmpfs)
        self.assertIn(",U,", omp[0] + ",", "the tmpfs must be chowned to the container user")
        self.assertIn("mode=0700", omp[0])
        self.assertIn("notmpcopyup", omp[0])
        # And the tree sits inside it, so the order of these two matters to podman, not to us.
        self.assertTrue(installer.C_TREE.startswith(installer.C_OMP + "/"))

    def test_nothing_else_is_mounted_and_no_socket_is_given(self):
        argv = self.args()
        self.assertEqual(len([a for a in argv if a.startswith("--mount=")]), 1)
        for bad in ("podman.sock", "/run/agentbox", "type=volume"):
            self.assertNotIn(bad, " ".join(argv))

    def test_it_runs_on_the_sealed_internal_network_only(self):
        argv = self.args()
        self.assertIn(f"--network={self.job.int_net}", argv)
        self.assertEqual(len([a for a in argv if a.startswith("--network=")]), 1)

    def test_the_proxy_is_the_only_way_out(self):
        env = {a.split("=", 1)[1].split("=", 1)[0]: a.split("=", 2)[-1]
               for a in self.args() if a.startswith("--env=")}
        self.assertEqual(env["HTTPS_PROXY"], f"http://{self.job.proxy_name}:3128")
        self.assertEqual(env["HTTP_PROXY"], f"http://{self.job.proxy_name}:3128")

    def test_it_carries_the_fixed_hardening(self):
        argv = " ".join(self.args())
        for flag in ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--userns=keep-id"):
            self.assertIn(flag, argv)

    def test_the_argv_is_audited(self):
        """`hardening.audit` is what refuses a weakened argv, and it runs on this one too -- an install
        container is not exempt from the posture every agentbox container has."""
        with mock.patch("agentbox.hardening.audit", side_effect=AgentboxError("refused")) as audit:
            with self.assertRaises(AgentboxError):
                self.args()
        self.assertEqual(audit.call_count, 1)

    def test_the_proxy_has_no_model_host_rule(self):
        """An install fetches packages. The single private address a session may reach is an exception made
        for the local model server, and an install has no business reaching a model API."""
        conf = self.job.squid_conf()
        self.assertNotIn("localmodel", conf)
        self.assertIn("http_access allow packages", conf)
        self.assertIn("http_access deny private", conf)
        self.assertEqual(conf.splitlines()[0].split(": ")[-1], "packages")

    def test_the_networks_are_isolated_and_the_internal_one_is_internal(self):
        a = self.job.podman
        self.job.start_infra()
        creates = [c for c in self.podman_calls() if c[:2] == ["network", "create"]]
        self.assertEqual(len(creates), 2)
        for c in creates:
            self.assertIn("isolate=strict", c)
            self.assertIn("--ipv6=false", c)
        internal = [c for c in creates if "--internal" in c]
        self.assertEqual([c[-1] for c in internal], [self.job.int_net])
        del a

    def test_teardown_removes_everything_it_made(self):
        self.job.teardown()
        removed = [c for c in self.podman_calls() if c[:1] == ["rm"] or c[:2] == ["network", "rm"]]
        names = [c[-1] for c in removed]
        self.assertEqual(sorted(names), sorted([self.job.name, self.job.proxy_name,
                                                self.job.int_net, self.job.egr_net]))

    def test_it_is_named_and_labelled_like_everything_else_agentbox_makes(self):
        """So `make clean` and the leftover checks see it. The project label is `(install)`, which no
        project can be called."""
        self.assertTrue(self.job.name.startswith(self.settings.name_prefix))
        labels = self.job.labels("install")
        self.assertEqual(labels["agentbox.project"], "(install)")
        self.assertEqual(labels["agentbox.session"], self.job.name)
        for k, v in self.settings.labels.items():
            self.assertEqual(labels[k], v)


class TheRun(SettingsCase):
    """`installer.install` end to end against the fake podman."""

    def setUp(self):
        super().setUp()
        os.environ["FAKE_PODMAN_IMAGE_JSON"] = json.dumps(IMAGE_DOC)
        self.addCleanup(os.environ.pop, "FAKE_PODMAN_IMAGE_JSON", None)
        self.declare(DECLARED)

    def declare(self, text):
        src = self.settings.profile_src("omp")
        os.makedirs(src, mode=0o700, exist_ok=True)
        with open(os.path.join(src, "plugins.toml"), "w") as f:
            f.write(text)

    def seed_state(self, plant=None):
        """The fake podman runs no container, so the state file the real install would write is seeded --
        and `_lock` refusing to invent one when it is missing is its own test below. `plant(tree)` is what
        else the container left in the tree, for the tests about an install that wrote something hostile."""
        # The container writes into the STAGING tree (that is what is mounted); the host swaps it in.
        tree = installer.staging_dir(self.settings, "omp")

        def write(argv, **kw):
            import subprocess
            if argv[:1] == ["run"] and "--rm" in argv:
                self.assertIn(f"src={os.path.realpath(tree)}", " ".join(argv), "the staging tree is mounted")
                os.makedirs(os.path.join(tree, installer.OURS), exist_ok=True)
                with open(os.path.join(tree, installer.STATE), "w") as f:
                    json.dump(STATE, f)
                with open(os.path.join(tree, "installed-marker"), "w") as f:
                    f.write("new")
                if plant is not None:
                    plant(tree)
            return subprocess.CompletedProcess(argv, 0, "", "")
        return write

    def run_install(self, plant=None, **kw):
        pod = Podman(self.settings.podman)
        real = pod.run
        write = self.seed_state(plant)

        self.run_kwargs = None

        def runner(argv, **kwargs):
            if argv[:1] == ["run"] and "--rm" in argv:
                self.run_kwargs = kwargs
                real(["--version"], check=False)          # keep the call log honest about ordering
                return write(argv, **kwargs)
            return real(argv, **kwargs)
        with mock.patch.object(pod, "run", side_effect=runner):
            return installer.install(self.settings, "omp", podman=pod, warn=getattr(self, "warn_to", lambda m: None),
                                     **kw)

    def test_the_install_container_gets_an_install_sized_timeout_not_the_question_sized_one(self):
        """The launcher's 120 s default is meant for `podman inspect`; on a cold host an install's clones and
        npm installs run past it."""
        self.run_install()
        self.assertEqual(self.run_kwargs.get("timeout"), installer.RUN_TIMEOUT)
        self.assertGreaterEqual(installer.RUN_TIMEOUT, 600)

    def test_the_lockfile_records_what_was_declared_and_what_omp_reported(self):
        doc = self.run_install()
        on_disk = read_json(installer.lock_path(self.settings, "omp"))
        self.assertEqual(on_disk, doc)
        self.assertEqual(doc["version"], installer.LOCK_VERSION)
        self.assertEqual(doc["state"], STATE)
        self.assertEqual([d.get("id") or d.get("name") for d in doc["declared"]],
                         ["egm@egm", "pi-lens", "pi-session-stats"])
        self.assertEqual([d["ref"] for d in doc["declared"] if "ref" in d], [SHA, REPO_SHA])

    def test_the_lockfile_records_the_image_it_was_built_against(self):
        """Plugins installed against one OMP must not be loaded by another unnoticed: the tree says which OMP
        (and which node major) it was built for."""
        doc = self.run_install()
        self.assertEqual(doc["image"]["cli_version"], "18.13.3")
        self.assertEqual(doc["image"]["node_major"], "26")
        self.assertEqual(doc["image"]["id"], "sha256:ompharness")
        self.assertEqual(doc["image"]["ref"], "localhost/agentbox-omp:latest")

    def test_the_lockfile_records_the_profile_hash(self):
        doc = self.run_install()
        self.assertTrue(doc["profile_hash"], "no profile hash recorded")

    def test_the_tree_is_replaced_not_updated(self):
        """OMP's package.json, bun.lock and installed_plugins.json are cumulative, so installing into a
        tree that already has plugins would leave removed ones installed and make the lockfile describe
        something else."""
        tree = installer.tree_dir(self.settings, "omp")
        os.makedirs(tree, exist_ok=True)
        with open(os.path.join(tree, "leftover"), "w") as f:
            f.write("from an older install")
        self.run_install()
        self.assertFalse(os.path.exists(os.path.join(tree, "leftover")))
        self.assertTrue(os.path.isfile(os.path.join(tree, "installed-marker")), "the built tree is in place")
        self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")), "no staging dir left")
        self.assertFalse(os.path.exists(tree + ".previous"), "the old tree is gone")

    def test_a_failed_install_keeps_the_previous_tree_and_its_lockfile(self):
        """One dead [[repo]] entry fails the install, but the build happens beside the tree, so the plugins
        that installed fine before stay in sessions: a failure leaves the tree as it was and says so."""
        first = self.run_install()
        tree = installer.tree_dir(self.settings, "omp")
        pod = Podman(self.settings.podman)
        real = pod.run

        def runner(argv, **kw):
            import subprocess
            if argv[:1] == ["run"] and "--rm" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "✘ Failed to link: package.json not found")
            return real(argv, **kw)
        with mock.patch.object(pod, "run", side_effect=runner), self.assertRaises(AgentboxError) as cm:
            installer.install(self.settings, "omp", podman=pod, warn=lambda m: None)
        self.assertIn("package.json not found", str(cm.exception))
        self.assertIn(f"previous tree at {tree} is kept", str(cm.exception))
        self.assertEqual(installer.read_lock(self.settings, "omp"), first, "the lockfile is the first install's")
        self.assertTrue(os.path.isfile(os.path.join(tree, "installed-marker")))
        self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")), "no staging dir left")

    def test_a_first_install_that_fails_leaves_no_tree_at_all(self):
        pod = Podman(self.settings.podman)
        real = pod.run

        def runner(argv, **kw):
            import subprocess
            if argv[:1] == ["run"] and "--rm" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "boom")
            return real(argv, **kw)
        with mock.patch.object(pod, "run", side_effect=runner), self.assertRaises(AgentboxError) as cm:
            installer.install(self.settings, "omp", podman=pod, warn=lambda m: None)
        self.assertNotIn("previous tree", str(cm.exception))
        self.assertFalse(os.path.exists(installer.tree_dir(self.settings, "omp")))
        self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")))

    def test_a_symlinked_tree_is_refused_rather_than_followed(self):
        tree = installer.tree_dir(self.settings, "omp")
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        os.symlink(self.mkdir("elsewhere"), tree)
        with self.assertRaises(AgentboxError) as cm:
            self.run_install()
        self.assertIn("symlink", str(cm.exception))

    def test_a_symlink_out_of_the_staging_tree_is_refused_and_the_tree_is_not_kept(self):
        """The staging tree is the output of a container that ran plugin install scripts. A link that
        leaves it would be read by the host (state.json), written through by the host (the lockfile), and
        mounted into every later session; so the whole install is refused, and the previous tree stays."""
        first = self.run_install()
        tree = installer.tree_dir(self.settings, "omp")
        outside = self.write("outside/secret", "host file")
        for name, target in (("node_modules/evil", outside),                 # absolute
                             ("node_modules/.bin/up", "../../../../outside"),   # relative, out of the tree
                             (".agentbox/state.json", outside)):               # the file the host reads
            with self.subTest(link=name):
                def plant(staging, name=name, target=target):
                    path = os.path.join(staging, name)
                    os.makedirs(os.path.dirname(path), exist_ok=True)
                    if os.path.lexists(path):
                        os.unlink(path)
                    os.symlink(target, path)
                with self.assertRaises(AgentboxError) as cm:
                    self.run_install(plant=plant)
                self.assertIn("symlink", str(cm.exception))
                self.assertIn("previous tree", str(cm.exception))
                self.assertEqual(installer.read_lock(self.settings, "omp"), first)
                self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")))
                self.assertFalse(os.path.islink(os.path.join(tree, name)), "the planted link reached the tree")

    def test_the_absolute_link_omp_plugin_link_writes_is_kept(self):
        """`omp plugin link` writes `node_modules/<pkg>` as an absolute link to the tree's container path;
        refusing every absolute link would refuse every `[[repo]]` install."""
        def plant(staging):
            os.makedirs(os.path.join(staging, "node_modules"), exist_ok=True)
            os.makedirs(os.path.join(staging, ".agentbox", "sources", "pi-x"), exist_ok=True)
            os.symlink(os.path.join(installer.C_TREE, ".agentbox", "sources", "pi-x"),
                       os.path.join(staging, "node_modules", "pi-x"))
        self.run_install(plant=plant)
        tree = installer.tree_dir(self.settings, "omp")
        self.assertTrue(os.path.islink(os.path.join(tree, "node_modules", "pi-x")))

    def test_absolute_links_are_only_kept_under_node_modules_and_inside_the_tree(self):
        c = installer.C_TREE
        for name, target in (("node_modules/up", os.path.join(c, "..", "..", ".ssh")),   # leaves the tree
                             ("node_modules/near", c + "-evil/x"),                       # a prefix, not inside
                             (".agentbox/state.json", os.path.join(c, ".agentbox", "x")),  # the host reads it
                             ("lib/x", os.path.join(c, "node_modules"))):                # not node_modules
            with self.subTest(link=name):
                root = self.mkdir(f"chk-{name.replace('/', '_')}")
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                os.symlink(target, path)
                with self.assertRaises(AgentboxError):
                    installer._check_links(root)

    def test_a_relative_symlink_inside_the_tree_is_kept(self):
        """npm writes `node_modules/.bin/<cmd> -> ../<pkg>/bin.js`; that is the tree working as intended."""
        def plant(staging):
            os.makedirs(os.path.join(staging, "node_modules", ".bin"))
            os.makedirs(os.path.join(staging, "node_modules", "pi-lens"))
            os.symlink("../pi-lens/cli.js", os.path.join(staging, "node_modules", ".bin", "pi-lens"))
            os.symlink(".", os.path.join(staging, "node_modules", "self"))
        self.run_install(plant=plant)
        tree = installer.tree_dir(self.settings, "omp")
        self.assertTrue(os.path.islink(os.path.join(tree, "node_modules", ".bin", "pi-lens")))

    def test_the_lockfile_is_read_and_written_without_following_links(self):
        """`_lock` on its own: the walk above is the first wall, this is the second. A state.json that is a
        link is not read; a planted install.json.tmp or install.json that is a link is not written
        through -- the host file behind it keeps its content, and the lockfile is a fresh regular file."""
        staging = self.mkdir("staging")
        os.makedirs(os.path.join(staging, installer.OURS))
        victim = self.write("victim.json", json.dumps(STATE))
        entries = plugins.parse(DECLARED)
        pin = {"ref": "x", "id": "", "cli_version": "", "node_major": ""}
        os.symlink(victim, os.path.join(staging, installer.STATE))
        with self.assertRaises(AgentboxError) as cm:
            installer._lock(self.settings, "omp", entries, pin, staging)
        self.assertIn("no readable state", str(cm.exception))
        os.unlink(os.path.join(staging, installer.STATE))
        with open(os.path.join(staging, installer.STATE), "w") as f:
            json.dump(STATE, f)
        lock = os.path.join(staging, installer.LOCKFILE)
        os.symlink(victim, lock + ".tmp")
        os.symlink(victim, lock)
        doc = installer._lock(self.settings, "omp", entries, pin, staging)
        self.assertEqual(read_json(victim), STATE, "the file behind the planted link was written through")
        self.assertFalse(os.path.islink(lock))
        self.assertEqual(read_json(lock), doc)
        self.assertFalse(os.path.lexists(lock + ".tmp"))
        # And `.agentbox` itself replaced by a link: O_NOFOLLOW guards the last component only.
        other = self.mkdir("elsewhere")
        import shutil
        shutil.rmtree(os.path.join(staging, installer.OURS))
        os.symlink(other, os.path.join(staging, installer.OURS))
        with self.assertRaises(AgentboxError) as cm:
            installer._lock(self.settings, "omp", entries, pin, staging)
        self.assertIn("not a directory", str(cm.exception))
        self.assertEqual(os.listdir(other), [])

    def test_a_second_install_of_the_same_agent_is_refused_while_one_runs(self):
        """Two at once would build in the same staging directory and swap over each other."""
        import fcntl
        tree = installer.tree_dir(self.settings, "omp")
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        fd = os.open(tree + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with self.assertRaises(AgentboxError) as cm:
            self.run_install()
        self.assertIn("another `ab profile install omp` is running", str(cm.exception))
        self.assertEqual([c for c in self.podman_calls() if c[:1] == ["run"]], [], "nothing was started")
        self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")))
        fcntl.flock(fd, fcntl.LOCK_UN)
        self.run_install()
        self.assertTrue(os.path.isfile(os.path.join(tree, "installed-marker")))
        self.assertTrue(os.path.isfile(tree + ".lock"), "the lock file stays; removing it would reopen the race")

    def test_an_interrupted_install_removes_its_staging_tree_too(self):
        """Not only an AgentboxError: Ctrl-C or a traceback in the middle must not leave `.building` beside
        the tree for the next install (or a curious session) to find."""
        first = self.run_install()
        tree = installer.tree_dir(self.settings, "omp")
        pod = Podman(self.settings.podman)
        real = pod.run

        def runner(argv, **kw):
            if argv[:1] == ["run"] and "--rm" in argv:
                raise KeyboardInterrupt
            return real(argv, **kw)
        with mock.patch.object(pod, "run", side_effect=runner), self.assertRaises(KeyboardInterrupt):
            installer.install(self.settings, "omp", podman=pod, warn=lambda m: None)
        self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")), "staging dir left")
        self.assertEqual(installer.read_lock(self.settings, "omp"), first, "the previous tree is kept")
        self.assertTrue(os.path.isfile(os.path.join(tree, "installed-marker")))
        names = [c[-1] for c in self.podman_calls() if c[:1] == ["rm"]]
        # each run has its own names, so the last run's proxy is the one that must have been removed
        prefix = f"{self.settings.name_prefix}install-omp-"
        self.assertTrue([n for n in names if n.startswith(prefix) and n.endswith("-proxy")], "teardown did not run")

    def test_a_symlinked_previous_tree_is_refused_before_anything_runs(self):
        tree = installer.tree_dir(self.settings, "omp")
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        os.symlink(self.mkdir("elsewhere"), tree + ".previous")
        with self.assertRaises(AgentboxError) as cm:
            self.run_install()
        self.assertIn("symlink", str(cm.exception))
        self.assertEqual([c for c in self.podman_calls() if c[:1] == ["run"]], [])
        self.assertTrue(os.path.islink(tree + ".previous"), "the link was removed or renamed through")
        with self.assertRaises(AgentboxError):
            installer._swap_in(self.mkdir("staging"), tree)
        self.assertTrue(os.path.islink(tree + ".previous"))

    def test_a_leftover_previous_tree_is_put_back_when_the_tree_is_missing(self):
        """An install interrupted between the two renames of the swap leaves the last good tree at
        `.previous` and nothing at the tree. The next install starts by putting it back, so a failure of
        that install still has a previous tree to keep."""
        first = self.run_install()
        tree = installer.tree_dir(self.settings, "omp")
        os.rename(tree, tree + ".previous")
        pod = Podman(self.settings.podman)
        real = pod.run

        def runner(argv, **kw):
            import subprocess
            if argv[:1] == ["run"] and "--rm" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "boom")
            return real(argv, **kw)
        warnings = []
        with mock.patch.object(pod, "run", side_effect=runner), self.assertRaises(AgentboxError) as cm:
            installer.install(self.settings, "omp", podman=pod, warn=warnings.append)
        self.assertIn(f"previous tree at {tree} is kept", str(cm.exception))
        self.assertTrue(any("interrupted" in w for w in warnings), warnings)
        self.assertEqual(installer.read_lock(self.settings, "omp"), first)
        self.assertFalse(os.path.lexists(tree + ".previous"))
        # And a successful install after a leftover `.previous` ends with one tree and nothing beside it.
        os.rename(tree, tree + ".previous")
        self.run_install()
        self.assertTrue(os.path.isfile(os.path.join(tree, "installed-marker")))
        self.assertFalse(os.path.lexists(tree + ".previous"))

    def test_no_state_means_no_lockfile_and_an_error(self):
        """An install that reported nothing is not an install that worked."""
        pod = Podman(self.settings.podman)
        with self.assertRaises(AgentboxError) as cm:
            installer.install(self.settings, "omp", podman=pod, warn=lambda m: None)
        self.assertIn("no readable state", str(cm.exception))
        self.assertIsNone(installer.read_lock(self.settings, "omp"))

    def test_a_failed_container_tears_everything_down(self):
        pod = Podman(self.settings.podman)
        real = pod.run

        def runner(argv, **kw):
            import subprocess
            if argv[:1] == ["run"] and "--rm" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "omp plugin install: boom")
            return real(argv, **kw)
        with mock.patch.object(pod, "run", side_effect=runner):
            with self.assertRaises(AgentboxError) as cm:
                installer.install(self.settings, "omp", podman=pod, warn=lambda m: None)
        self.assertIn("boom", str(cm.exception))
        names = [c[-1] for c in self.podman_calls() if c[:1] == ["rm"] or c[:2] == ["network", "rm"]]
        run = [n for n in names if n.endswith("-proxy")][-1][:-len("-proxy")]     # this run's own name
        for n in (run, f"{run}-proxy", f"{run}-int", f"{run}-egr"):
            self.assertIn(n, names, "an install that failed left something running")

    def test_nothing_declared_is_an_error_not_an_empty_tree(self):
        self.declare("# nothing yet\n")
        with self.assertRaises(AgentboxError) as cm:
            self.run_install()
        self.assertIn("declares no plugins", str(cm.exception))

    def test_dry_run_changes_nothing(self):
        doc = installer.install(self.settings, "omp", podman=Podman(self.settings.podman),
                                warn=lambda m: None, dry_run=True)
        self.assertTrue(doc["dry_run"])
        self.assertIn("omp plugin marketplace add", doc["script"])
        self.assertFalse(os.path.exists(installer.tree_dir(self.settings, "omp")))
        self.assertEqual([c for c in self.podman_calls() if c[:1] == ["run"]], [])

    def test_a_missing_image_says_which_make_target_to_run(self):
        os.environ["FAKE_PODMAN_IMAGE_JSON"] = "{}"
        with self.assertRaises(AgentboxError) as cm:
            self.run_install()
        self.assertIn("make omp-image", str(cm.exception))


def bun_lock(pkgs):
    """A Bun text lockfile as Bun writes one: trailing commas included."""
    body = "".join(f'    "{n}": ["{n}@{v}", "", {{}}, "{i}"],\n' for n, v, i in pkgs)
    return '{\n  "lockfileVersion": 1,\n  "workspaces": {"": {"name": "omp-plugins",},},\n  "packages": {\n' + body + "  },\n}\n"


class Resolved(SettingsCase):
    """plugins.toml pins the packages it names, not what they pull in. Every install records
    each installed package with its version and integrity, and says what changed since the install before."""
    declare, seed_state, run_install = TheRun.declare, TheRun.seed_state, TheRun.run_install

    def setUp(self):
        super().setUp()
        os.environ["FAKE_PODMAN_IMAGE_JSON"] = json.dumps(IMAGE_DOC)
        self.addCleanup(os.environ.pop, "FAKE_PODMAN_IMAGE_JSON", None)
        self.declare(DECLARED)

    def install_with(self, pkgs):
        self.warned = []
        self.warn_to = self.warned.append
        return self.run_install(plant=lambda tree: open(os.path.join(tree, "bun.lock"), "w").write(bun_lock(pkgs)))

    def test_the_lockfile_records_every_package_bun_resolved(self):
        doc = self.install_with([("pi-lens", "4.4.9", "sha512-AAA="), ("@scope/dep", "1.0.0", "sha512-BBB=")])
        self.assertEqual(doc["resolved"], [
            {"name": "@scope/dep", "version": "1.0.0", "integrity": "sha512-BBB=", "where": "bun.lock"},
            {"name": "pi-lens", "version": "4.4.9", "integrity": "sha512-AAA=", "where": "bun.lock"}])
        self.assertEqual(doc["resolved_from"], ["bun.lock"])
        self.assertTrue([w for w in self.warned if "2 package(s) installed in all" in w], self.warned)
        self.assertNotIn("resolved_changes", doc, "a first install has nothing to compare with")

    def test_a_second_install_reports_what_moved_and_a_changed_integrity_first(self):
        self.install_with([("pi-lens", "4.4.9", "sha512-AAA="), ("dep", "1.0.0", "sha512-BBB="),
                           ("gone", "2.0.0", "sha512-CCC=")])
        doc = self.install_with([("pi-lens", "4.4.9", "sha512-ZZZ="), ("dep", "1.1.0", "sha512-DDD=")])
        ch = doc["resolved_changes"]
        self.assertEqual(ch["added"], ["dep@1.1.0"])
        self.assertEqual(ch["removed"], ["dep@1.0.0", "gone@2.0.0"])
        self.assertEqual(ch["integrity"], ["pi-lens@4.4.9"])
        text = "\n".join(self.warned)
        self.assertIn("DIFFERENT INTEGRITY", text)
        self.assertLess(text.index("! pi-lens@4.4.9"), text.index("+ dep@1.1.0"))
        self.assertIn("- gone@2.0.0", text)
        # and a session started now says so
        lines = installer.staleness(self.settings, "omp", {}, declared=None)
        self.assertTrue([ln for ln in lines if "changed 4 package version(s)" in ln], lines)

    def test_an_unchanged_set_says_so_and_a_session_says_nothing(self):
        pkgs = [("pi-lens", "4.4.9", "sha512-AAA=")]
        self.install_with(pkgs)
        self.install_with(pkgs)
        self.assertTrue([w for w in self.warned if "same as the previous" in w], self.warned)
        self.assertEqual(installer.staleness(self.settings, "omp", {}, declared=None), [])

    def test_a_session_stops_repeating_the_change_after_a_week(self):
        self.install_with([("a", "1.0.0", "sha512-A=")])
        self.install_with([("a", "1.0.1", "sha512-B=")])
        lock = installer.read_lock(self.settings, "omp")
        now = lock["installed_at"] + installer.RESOLVED_CHANGE_DAYS * 86400 + 1
        self.assertEqual(installer._resolved_notes("omp", lock, self.settings, now=now), [])
        self.assertTrue(installer._resolved_notes("omp", lock, self.settings, now=lock["installed_at"] + 60))

    def test_a_lockfile_from_before_the_record_is_named_at_session_start(self):
        self.install_with([("a", "1.0.0", "sha512-A=")])
        path = installer.lock_path(self.settings, "omp")
        doc = read_json(path)
        del doc["resolved"]
        with open(path, "w") as f:
            json.dump(doc, f)
        lines = installer.staleness(self.settings, "omp", {}, declared=None)
        self.assertTrue([ln for ln in lines if "records no resolved package set" in ln], lines)
        self.install_with([("a", "1.0.0", "sha512-A=")])
        self.assertTrue([w for w in self.warned if "this install is the baseline" in w], self.warned)

    def test_an_unreadable_bun_lock_fails_the_install_and_keeps_the_previous_tree(self):
        first = self.install_with([("a", "1.0.0", "sha512-A=")])
        with self.assertRaises(AgentboxError) as cm:
            self.run_install(plant=lambda tree: open(os.path.join(tree, "bun.lock"), "w").write("{not json"))
        self.assertIn("not readable as a lockfile", str(cm.exception))
        self.assertEqual(installer.read_lock(self.settings, "omp"), first)

    def test_a_bun_lock_that_is_a_link_is_not_read(self):
        victim = self.write("victim.lock", bun_lock([("x", "1.0.0", "sha512-A=")]))
        with self.assertRaises(AgentboxError):
            self.run_install(plant=lambda tree: os.symlink(victim, os.path.join(tree, "bun.lock")))


class ResolvedAccuracy(SettingsCase):
    """The record holds what was installed, the change report only real changes, and nothing the container
    wrote reaches the terminal raw."""

    def test_dev_and_absent_optional_npm_packages_are_not_recorded(self):
        root = self.mkdir("pkg")
        os.makedirs(os.path.join(root, "node_modules", "here"))
        lock = {"packages": {"node_modules/run": {"version": "1.0.0"},
                             "node_modules/devonly": {"version": "2.0.0", "dev": True},
                             "node_modules/here": {"version": "3.0.0", "optional": True},
                             "node_modules/other-os": {"version": "4.0.0", "optional": True, "os": ["darwin"]}}}
        self.assertEqual([r["name"] for r in installer.resolved_npm(lock, "npm", root=root)], ["run", "here"])
        v1 = {"dependencies": {"a": {"version": "1.0.0"}, "d": {"version": "1.0.0", "dev": True}}}
        self.assertEqual([r["name"] for r in installer.resolved_npm(v1, "npm")], ["a"])

    def test_another_platforms_bun_package_is_not_recorded(self):
        root = self.mkdir("tree")
        os.makedirs(os.path.join(root, "node_modules", "@img", "sharp-linux-x64"))
        os.makedirs(os.path.join(root, "node_modules", "a", "node_modules", "@s", "b"))
        doc = {"packages": {"@img/sharp-linux-x64": ["@img/sharp-linux-x64@1.0.0", "", {"os": "linux"}, ""],
                            "@img/sharp-darwin-arm64": ["@img/sharp-darwin-arm64@1.0.0", "", {"os": "darwin"}, ""],
                            "a/@s/b": ["@s/b@2.0.0", "", {"cpu": "x64"}, ""],
                            "plain": ["plain@1.0.0", "", {}, ""]}}
        self.assertEqual(sorted(r["name"] for r in installer.resolved_bun(doc, root=root)),
                         ["@img/sharp-linux-x64", "@s/b", "plain"])

    def test_an_occurrence_without_integrity_is_not_a_different_integrity(self):
        before = [{"name": "lodash", "version": "4.17.21", "integrity": "sha512-A=", "where": "npm"}]
        after = before + [{"name": "lodash", "version": "4.17.21", "integrity": "", "where": "git/kit"}]
        self.assertEqual(installer.resolved_changes(before, after)["integrity"], [])
        self.assertEqual(installer.resolved_changes(after, before)["integrity"], [])
        changed = [dict(before[0], integrity="sha512-B=")]
        self.assertEqual(installer.resolved_changes(before, changed)["integrity"], ["lodash@4.17.21"])

    def test_names_are_escaped_and_the_report_names_the_whole_lockfile(self):
        ch = {"added": [f"evil\x1b]52;c;AAAA\x07@{i}" for i in range(25)], "removed": [], "integrity": []}
        lines = installer.install_report("omp", {"resolved": [], "resolved_from": ["bun.lock"],
                                                 "resolved_changes": ch}, {}, lockfile="/t/.agentbox/install.json")
        text = "\n".join(lines)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x07", text)
        self.assertIn("\\x1b", text)
        self.assertIn("/t/.agentbox/install.json", lines[0])
        self.assertIn("and 5 more, under resolved_changes in /t/.agentbox/install.json", lines[-1])
        self.assertNotIn("these came with them", text)


class TreeFileReads(SettingsCase):
    """`_read_tree_file` reads what the install container left without following it anywhere or waiting."""

    def test_a_link_a_fifo_and_an_oversized_file_are_refused(self):
        d = self.mkdir("tree")
        target = self.write("tree/real.lock", "{}")
        os.symlink("real.lock", os.path.join(d, "link.lock"))      # relative, inside the tree
        os.mkfifo(os.path.join(d, "fifo.lock"))
        for name in ("link.lock", "fifo.lock"):
            with self.subTest(name=name), self.assertRaises(AgentboxError):
                installer._read_tree_file(os.path.join(d, name))
        with mock.patch.object(installer, "RESOLVED_MAX_BYTES", 1), self.assertRaises(AgentboxError):
            installer._read_tree_file(target)
        self.assertEqual(installer._read_tree_file(target), "{}")
        self.assertIsNone(installer._read_tree_file(os.path.join(d, "absent.lock")))

    def test_a_link_swapped_in_after_the_check_is_not_followed(self):
        d = self.mkdir("tree")
        secret = self.write("secret", "TOPSECRET")
        path = os.path.join(d, "bun.lock")
        os.symlink(secret, path)
        real_lstat = os.lstat
        with mock.patch.object(installer.os, "lstat",
                               side_effect=lambda p: real_lstat(secret) if p == path else real_lstat(p)):
            with self.assertRaises(OSError):
                installer._read_tree_file(path)


class LenientJson(unittest.TestCase):
    def test_trailing_commas_and_comments_go_but_not_inside_strings(self):
        text = '{\n  // a comment\n  "a": "x // not a comment, ",\n  "b": "q\\"uote,]",\n  "c": [1, 2,],\n}\n'
        self.assertEqual(installer.loads_lenient(text), {"a": "x // not a comment, ", "b": 'q"uote,]', "c": [1, 2]})


class ResolvedParsers(SettingsCase):
    def test_npm_lockfile_v3_and_v1(self):
        v3 = {"lockfileVersion": 3, "packages": {
            "": {"name": "agentbox-pi-packages"},
            "node_modules/@ex/tools": {"version": "1.2.3", "integrity": "sha512-T="},
            "node_modules/@ex/tools/node_modules/dep": {"version": "0.1.0", "integrity": "sha512-D="},
            "node_modules/linked": {"resolved": "../x", "link": True},
            "../x": {"version": "9.9.9"}}}
        self.assertEqual([(r["name"], r["version"], r["integrity"]) for r in installer.resolved_npm(v3, "npm")],
                         [("@ex/tools", "1.2.3", "sha512-T="), ("dep", "0.1.0", "sha512-D="),
                          ("linked", "link:../x", "")])
        v1 = {"lockfileVersion": 1, "dependencies": {"a": {"version": "1.0.0", "integrity": "sha1-A=",
                                                           "dependencies": {"b": {"version": "2.0.0"}}}}}
        self.assertEqual([(r["name"], r["version"]) for r in installer.resolved_npm(v1, "npm")],
                         [("a", "1.0.0"), ("b", "2.0.0")])

    def test_a_pi_tree_is_read_from_the_prefix_and_each_git_package(self):
        tree = self.mkdir("pitree")
        entries = plugins.parse('[[npm]]\nname = "@ex/tools"\nversion = "1.2.3"\n\n[[repo]]\nname = "kit"\n'
                                f'url = "https://example.com/kit.git"\nref = "{REPO_SHA}"\nextension_dir = "pkg"\n',
                                plugins.sections_for("pi"))
        os.makedirs(os.path.join(tree, "npm"))
        os.makedirs(os.path.join(tree, "git", "kit", "pkg"))
        with open(os.path.join(tree, "npm", "package-lock.json"), "w") as f:
            json.dump({"packages": {"node_modules/@ex/tools": {"version": "1.2.3", "integrity": "sha512-T="}}}, f)
        with open(os.path.join(tree, "git", "kit", "pkg", "package-lock.json"), "w") as f:
            json.dump({"packages": {"node_modules/left-pad": {"version": "1.3.0", "integrity": "sha512-L="}}}, f)
        rows, read = installer.resolved_set("pi", tree, entries)
        self.assertEqual([(r["name"], r["where"]) for r in rows], [("@ex/tools", "npm"), ("left-pad", "git/kit")])
        self.assertEqual(read, ["npm/package-lock.json", "git/kit/pkg/package-lock.json"])

    def test_claude_records_nothing_and_says_nothing(self):
        self.assertEqual(installer.resolved_set("claude", self.mkdir("t"), []), ([], []))
        self.assertEqual(installer._resolved_notes("claude", {}, self.settings), [])

    def test_a_bogus_integrity_is_not_recorded_as_one(self):
        [r] = installer.resolved_bun({"packages": {"x": ["x@1.0.0", "", {}, "not-an-integrity"]}})
        self.assertEqual(r["integrity"], "")


class ReadLock(SettingsCase):
    """`installer.read_lock(settings, agent)`: the parsed install.json, or None. The session log reads it,
    so it must never raise: unreadable means "cannot tell"."""

    def put(self, text):
        path = installer.lock_path(self.settings, "omp")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def test_the_parsed_lockfile(self):
        self.put(json.dumps({"version": 1, "installed_at": 5}))
        self.assertEqual(installer.read_lock(self.settings, "omp"), {"version": 1, "installed_at": 5})

    def test_none_for_missing_broken_or_non_object(self):
        self.assertIsNone(installer.read_lock(self.settings, "omp"))
        for text in ("{not json", "[1, 2]", "", "\xff"):
            with self.subTest(text=text):
                self.put(text)
                self.assertIsNone(installer.read_lock(self.settings, "omp"))


class TheCli(SettingsCase):
    def test_install_is_a_profile_subcommand(self):
        code, out = self.ab("profile", "install", "--help")
        self.assertEqual(code, 0)
        self.assertIn("plugins.toml", out)

    def test_it_names_the_agent_explicitly(self):
        """No default agent: an install replaces a tree, so which agent is not something to guess."""
        code, out = self.ab("profile", "install")
        self.assertNotEqual(code, 0)
        self.assertIn("agent", out)

    def test_dry_run_prints_the_script_and_touches_nothing(self):
        src = self.settings.profile_src("omp")
        os.makedirs(src, mode=0o700, exist_ok=True)
        with open(os.path.join(src, "plugins.toml"), "w") as f:
            f.write(DECLARED)
        os.environ["FAKE_PODMAN_IMAGE_JSON"] = json.dumps(IMAGE_DOC)
        self.addCleanup(os.environ.pop, "FAKE_PODMAN_IMAGE_JSON", None)
        code, out = self.ab("profile", "install", "omp", "--dry-run")
        self.assertEqual(code, 0, out)
        self.assertIn("omp plugin install egm@egm", out)
        self.assertFalse(os.path.exists(installer.tree_dir(self.settings, "omp")))

    def test_the_installed_list_escapes_what_the_container_reported(self):
        doc = {"image": {"ref": "localhost/agentbox-omp", "cli_version": "1", "node_major": "26"},
               "state": {"npm": [{"name": "evil\x1b]52;c;AAAA\x07", "version": "1.0.0"}]}, "entries": []}
        with mock.patch.object(installer, "install", return_value=doc):
            code, out = self.ab("profile", "install", "omp")
        self.assertEqual(code, 0, out)
        self.assertNotIn("\x1b", out)
        self.assertIn("evil\\x1b", out)


NEW = "72d06f52a248aaaabbbbccccddddeeeeffff0000"


class Resolve(SettingsCase):
    """`ab profile install <agent> --resolve` prints each pin beside what its source has today, so a
    bump is one command rather than a `git ls-remote` per entry."""

    def setUp(self):
        super().setUp()
        os.environ["FAKE_PODMAN_IMAGE_JSON"] = json.dumps(IMAGE_DOC)
        self.addCleanup(os.environ.pop, "FAKE_PODMAN_IMAGE_JSON", None)
        src = self.settings.profile_src("omp")
        os.makedirs(src, mode=0o700, exist_ok=True)
        with open(os.path.join(src, "plugins.toml"), "w") as f:
            f.write(DECLARED)
        self.entries = plugins.load(os.path.join(src, "plugins.toml"), plugins.sections_for("omp"))

    def answer(self, stdout):
        """A podman whose resolve container prints `stdout`; records the run argv."""
        import subprocess
        pod = Podman(self.settings.podman)
        real = pod.run
        self.argv = None

        def runner(argv, **kw):
            if argv[:1] == ["run"] and "--rm" in argv:
                self.argv = argv
                return subprocess.CompletedProcess(argv, 0, stdout, "")
            return real(argv, **kw)
        return mock.patch.object(pod, "run", side_effect=runner), pod

    def test_the_script_asks_git_for_head_and_npm_for_latest_and_never_clones(self):
        script = installer.resolve_script(self.entries)
        self.assertIn("git ls-remote https://github.com/google/elephant-goldfish-model.git HEAD", script)
        self.assertIn("git ls-remote https://github.com/TimothyStephens/pi-session-stats.git HEAD", script)
        self.assertIn("pi-lens", script)
        self.assertNotIn("git clone", script)
        self.assertNotIn("omp plugin", script)

    def test_the_container_mounts_nothing_of_the_host(self):
        out = "".join(f"AB-RESOLVE\t{i}\tok\t{v}\n" for i, v in enumerate([f"{SHA}\tHEAD", "4.4.9",
                                                                             f"{REPO_SHA}\tHEAD"]))
        patch, pod = self.answer(out)
        with patch:
            installer.resolve(self.settings, "omp", podman=pod)
        self.assertFalse([a for a in self.argv if a.startswith("--mount")], self.argv)
        self.assertFalse(os.path.exists(installer.tree_dir(self.settings, "omp")))
        self.assertFalse(os.path.exists(installer.staging_dir(self.settings, "omp")))

    def test_newer_current_and_failed_entries_are_told_apart(self):
        out = (f"AB-RESOLVE\t0\tok\t{NEW}\tHEAD\n"
               "AB-RESOLVE\t1\tok\t4.4.9\n"
               "AB-RESOLVE\t2\terr\tfatal: repository not found\n")
        rows = installer.parse_resolve(out, self.entries)
        self.assertEqual([(r["current"], r["error"]) for r in rows],
                         [(NEW, None), ("4.4.9", None), (None, "fatal: repository not found")])

    def test_a_garbled_answer_is_an_error_not_a_pin(self):
        rows = installer.parse_resolve("AB-RESOLVE\t0\tok\tmain\nAB-RESOLVE\t1\tok\t<html>\n", self.entries)
        self.assertTrue(all(r["current"] is None and r["error"] for r in rows), rows)

    def test_the_cli_prints_the_pins_to_paste_and_exits_1_when_one_could_not_be_checked(self):
        out = (f"AB-RESOLVE\t0\tok\t{NEW}\tHEAD\n"
               "AB-RESOLVE\t1\tok\t4.5.1\n"
               "AB-RESOLVE\t2\terr\tfatal: repository not found\n")
        patch, pod = self.answer(out)
        with patch, mock.patch("agentbox.cli_profile.Podman", return_value=pod):
            code, text = self.ab("profile", "install", "omp", "--resolve")
        self.assertEqual(code, 1, text)
        self.assertIn(f'ref = "{NEW}"', text)
        self.assertIn('version = "4.5.1"', text)
        self.assertIn("could not tell: fatal: repository not found", text)
        self.assertIn("2 of 3 entries have a newer pin, 1 could not be checked", text)

    def test_resolve_with_dry_run_prints_the_script_only(self):
        code, text = self.ab("profile", "install", "omp", "--resolve", "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertIn("git ls-remote", text)
