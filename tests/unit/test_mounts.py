import os
import subprocess
import unittest

from agentbox import mounts
from agentbox.errors import AgentboxError

from .helpers import TempCase


class MountPlanTest(TempCase):
    def setUp(self):
        super().setUp()
        self.root = self.mkdir("proj")
        subprocess.run(["git", "init", "-q", self.root], check=True)
        for rel in (".env", ".env.local", ".env.example", ".env.sample", ".env.template", "app.pem", "tls/x.key",
                    "sub/.env", "sub/.env.dev", "deep/a/b/.env.production", "secrets/db.txt",
                    "node_modules/pkg/.env", ".venv/.env", "big/data/.env", "compose.yml", "svc/compose.yaml",
                    "keep.txt", ".env.dev"):
            self.write(os.path.join("proj", rel), "SECRET=1\n")
        os.symlink("/etc/hostname", os.path.join(self.root, "link.pem"))

    def by_dst(self, plan):
        return {os.path.relpath(m.dst, self.root): m for m in plan.mounts}

    def test_masks(self):
        p = mounts.plan(root=self.root, mask_skip=["big"])
        m = self.by_dst(p)
        for masked in (".env.local", "app.pem", "tls/x.key", "deep/a/b/.env.production"):
            self.assertEqual(m[masked].kind, "mask", masked)
        for exempt in (".env.example", ".env.sample", ".env.template", ".env.dev", "sub/.env.dev", "keep.txt"):
            self.assertNotIn(exempt, m, exempt)
        for skipped in ("node_modules/pkg/.env", ".venv/.env", "big/data/.env", "link.pem"):
            self.assertNotIn(skipped, m, skipped)
        self.assertEqual(m["secrets"].kind, "tmpfs")
        self.assertNotIn("secrets/db.txt", m)

    def test_dev_swap(self):
        m = self.by_dst(mounts.plan(root=self.root))
        self.assertEqual((m[".env"].kind, m[".env"].src), ("bind", os.path.join(self.root, ".env.dev")))
        self.assertFalse(m[".env"].ro)
        self.assertEqual(m["sub/.env"].src, os.path.join(self.root, "sub", ".env.dev"))

    def test_a_dev_swap_in_a_read_only_grant_hides_its_target(self):
        """The agent sees the stand-in whether the swap mount is read-only or not, so the grant scan must not
        report the real .env behind it (11 Nov: `hidden` required `not m.ro`, which no read-only cover needs --
        they all bind a path onto itself)."""
        ref = self.mkdir("ref")
        self.write("ref/.env", "REAL=1\n")
        self.write("ref/.env.dev", "DEV=1\n")
        p = mounts.plan(root=self.root, data_ro=[ref])
        env = os.path.join(ref, ".env")
        swap = next(m for m in p.mounts if m.dst == env)
        self.assertEqual((swap.kind, swap.ro), ("bind", True))
        self.assertIn(os.path.realpath(env), mounts.hidden(p))
        self.assertNotIn(os.path.realpath(os.path.join(self.root, ".git", "hooks")), mounts.hidden(p),
                         "a read-only cover is still readable, so still not hidden")

    def test_dev_swap_creates_missing_env(self):
        root = self.mkdir("proj2")
        self.write("proj2/.env.dev", "A=1\n")
        p = mounts.plan(root=root)
        self.assertEqual(p.create_files, [os.path.join(root, ".env")])
        mounts.prepare(p)
        st = os.stat(os.path.join(root, ".env"))
        self.assertEqual((st.st_size, st.st_mode & 0o777), (0, 0o600))

    def test_custom_swap_masks_target_without_dev_file(self):
        # A legal custom swap: the destination is a masked name and the stand-in is not (audit F6).
        self.write("proj/.env.local", "X=1\n")
        m = self.by_dst(mounts.plan(root=self.root, swap={".env": ".env.dev", ".env.local": ".env.local.dev"}))
        self.assertEqual(m[".env.local"].kind, "mask")

    def test_git_overlays(self):
        p = mounts.plan(root=self.root)
        m = self.by_dst(p)
        self.assertTrue(m[".git/hooks"].ro)
        self.assertTrue(m[".git/config"].ro)
        self.assertEqual(m["."].kind, "bind")
        self.assertFalse(m["."].ro)

    def test_git_hooks_created_when_missing_and_submodules(self):
        import shutil
        shutil.rmtree(os.path.join(self.root, ".git", "hooks"))
        sub = self.mkdir("proj", ".git", "modules", "lib")
        self.write("proj/.git/modules/lib/HEAD", "ref: refs/heads/main\n")
        self.write("proj/.git/modules/lib/config", "[core]\n")
        self.mkdir("proj", ".git", "modules", "lib", "objects")
        self.mkdir("proj", ".git", "modules", "lib", "refs")
        p = mounts.plan(root=self.root)
        self.assertIn(os.path.join(self.root, ".git", "hooks"), p.create_dirs)
        m = self.by_dst(p)
        self.assertTrue(m[".git/modules/lib/hooks"].ro)
        self.assertTrue(m[".git/modules/lib/config"].ro)
        self.assertTrue(os.path.isdir(sub))

    def test_git_file_is_noted(self):
        root = self.mkdir("wt")
        self.write("wt/.git", "gitdir: /elsewhere\n")
        self.assertTrue(mounts.plan(root=root).notes)

    def test_compose_ro(self):
        m = self.by_dst(mounts.plan(root=self.root, compose="ro"))
        self.assertTrue(m["compose.yml"].ro)
        self.assertTrue(m["svc/compose.yaml"].ro)
        m = self.by_dst(mounts.plan(root=self.root, compose="rw"))
        self.assertNotIn("compose.yml", m)

    def test_data_grants(self):
        ro, rw = self.mkdir("raw"), self.mkdir("out")
        self.write("raw/.env", "X")
        self.write("raw/.env.dev", "Y")
        m = {x.dst: x for x in mounts.plan(root=self.root, data_ro=[ro], data_rw=[rw]).mounts}
        self.assertTrue(m[ro].ro)
        self.assertFalse(m[rw].ro)
        self.assertTrue(m[os.path.join(ro, ".env")].ro, "a dev swap inside a read-only grant stays read-only")

    def test_tmpfs_never_copies_up(self):
        self.assertIn(",notmpcopyup", mounts.Mount("tmpfs", "/a/secrets").podman_arg())

    def test_podman_arg(self):
        self.assertEqual(mounts.Mount("mask", "/a/.env").podman_arg(mask_file="/run/s/mask-empty"),
                         "--mount=type=bind,src=/run/s/mask-empty,dst=/a/.env,ro")
        self.assertEqual(mounts.Mount("bind", "/a", "/a", ro=True).podman_arg(), "--mount=type=bind,src=/a,dst=/a,ro")


class NothingInsideADirectoryMask(MountPlanTest):
    """Audit 6 Oct, N2: a git dir or compose file under secrets/ must not get a real bind over the empty
    cover (podman would mount it after the tmpfs and show the real file)."""

    def test_no_mount_under_a_masked_dir(self):
        vault = os.path.join(self.root, "secrets", "vault")
        os.makedirs(vault)
        subprocess.run(["git", "init", "-q", vault], check=True)
        self.write("proj/secrets/compose.yaml", "services: {}\n")
        plan = mounts.plan(root=self.root, compose="ro")
        under = [d for d in self.by_dst(plan) if d.startswith("secrets/")]
        self.assertEqual(under, [], "nothing is mounted inside the secrets/ mask")
        self.assertEqual(self.by_dst(plan)["secrets"].kind, "tmpfs")
        self.assertFalse([d for d in plan.create_dirs if "/secrets/" in d])


class HardLinks(MountPlanTest):
    """Audit 6 Oct, N4: another name of a covered file is masked too."""

    def test_other_names_masked(self):
        os.link(os.path.join(self.root, "secrets", "db.txt"), os.path.join(self.root, "keep-db.txt"))
        os.link(os.path.join(self.root, ".env"), os.path.join(self.root, "sub", "copy-of-env"))
        os.link(os.path.join(self.root, ".git", "config"), os.path.join(self.root, "gitcfg"))
        plan = mounts.plan(root=self.root)
        d = self.by_dst(plan)
        for rel in ("keep-db.txt", "sub/copy-of-env", "gitcfg"):
            self.assertEqual(d.get(rel).kind if d.get(rel) else None, "mask", rel)
        self.assertNotIn("keep.txt", d)


class UserMasks(TempCase):
    """The project's own masks (`mask`, decisions.md 10 Nov): a NAME covers every file or directory of that
    name in every grant, a PATH (`./x` or with a '/') covers one path under the root. Empty, read-only, and
    on top of the secret masks -- never a substitution."""

    def setUp(self):
        super().setUp()
        self.root = self.mkdir("proj")
        for rel in ("data/app.db", "dev/data/app.db", "sub/repo/data/x.db", "deploy/state/s.json",
                    "data.txt", "notes/data.txt", "app.py", ".env", ".env.dev", "node_modules/data/x"):
            self.write(os.path.join("proj", rel), "x\n")

    def by_dst(self, plan):
        return {os.path.relpath(m.dst, self.root): m for m in plan.mounts}

    def test_a_name_masks_every_directory_and_file_of_that_name(self):
        p = mounts.plan(root=self.root, mask=["data", "data.txt"])
        m = self.by_dst(p)
        for d in ("data", "dev/data", "sub/repo/data"):
            self.assertEqual((m[d].kind, m[d].ro), ("tmpfs", True), d)
        for fn in ("data.txt", "notes/data.txt"):
            self.assertEqual(m[fn].kind, "mask", fn)
        self.assertNotIn("node_modules/data", m, "the walk skips what the secret-mask walk skips")
        self.assertNotIn("app.py", m)
        self.assertEqual(p.create_dirs, [])

    def test_a_path_masks_only_that_path_under_the_root(self):
        m = self.by_dst(mounts.plan(root=self.root, mask=["./data", "deploy/state"]))
        self.assertEqual(m["data"].kind, "tmpfs")
        self.assertEqual(m["deploy/state"].kind, "tmpfs")
        self.assertNotIn("dev/data", m, "./data is root-only")
        self.assertNotIn("sub/repo/data", m)

    def test_a_missing_path_is_created_and_masked(self):
        p = mounts.plan(root=self.root, mask=["./future"])
        full = os.path.join(self.root, "future")
        self.assertEqual(p.create_dirs, [full])
        self.assertEqual(self.by_dst(p)["future"].kind, "tmpfs")
        self.assertTrue(any("does not exist yet" in n for n in p.notes), p.notes)
        mounts.prepare(p)
        self.assertTrue(os.path.isdir(full))

    def test_a_masked_file_wins_over_the_dev_swap(self):
        m = self.by_dst(mounts.plan(root=self.root, mask=[".env"]))
        self.assertEqual(m[".env"].kind, "mask", "masked, not substituted by .env.dev")

    def test_nothing_is_mounted_inside_a_masked_directory(self):
        self.write("proj/data/secrets/k.txt", "x\n")
        self.write("proj/data/.env", "x\n")
        m = self.by_dst(mounts.plan(root=self.root, mask=["./data"]))
        self.assertEqual([k for k in m if k.startswith("data/")], [])

    def test_nested_masks_collapse_to_the_outer_one(self):
        m = self.by_dst(mounts.plan(root=self.root, mask=["./data", "data/sub"]))
        self.assertIn("data", m)
        self.assertNotIn("data/sub", m)

    def test_masks_apply_in_a_read_only_data_grant_too(self):
        ro = self.mkdir("ro")
        self.write("ro/data/live.db", "x\n")
        m = {m.dst: m for m in mounts.plan(root=self.root, data_ro=[ro], mask=["data"]).mounts}
        self.assertEqual(m[os.path.join(ro, "data")].kind, "tmpfs")

    def test_a_grant_root_is_never_masked_and_masked_paths_are_hidden(self):
        p = mounts.plan(root=self.root, mask=["./.", "proj"])    # "./." normalises to the root itself
        self.assertNotIn(self.root, [m.dst for m in p.mounts if m.kind == "tmpfs"])
        p = mounts.plan(root=self.root, mask=["data"])
        self.assertIn(os.path.realpath(os.path.join(self.root, "data")), mounts.hidden(p))
        self.assertIn(os.path.realpath(os.path.join(self.root, "dev", "data")), mounts.covered(p, [self.root]))


class WidenedSecretNames(TempCase):
    """Review item 28 (16 Nov): the mask list grew by `*.env`, `.netrc`, `.pgpass`, `*.p12`, `*.pfx`, `*.jks`.
    The dev swap and the exact-name exemptions are unchanged by it."""

    def setUp(self):
        super().setUp()
        self.root = self.mkdir("proj")
        for rel in ("prod.env", ".netrc", ".pgpass", "tls/cert.p12", "tls/store.pfx", "jvm/keystore.jks",
                    "example.env", ".env", ".env.dev", ".env.example", "notes.txt", "schema.sql"):
            self.write(os.path.join("proj", rel), "SECRET=1\n")

    def test_the_new_names_are_masked_and_the_exemptions_and_swap_still_hold(self):
        m = {os.path.relpath(x.dst, self.root): x for x in mounts.plan(root=self.root).mounts}
        for masked in ("prod.env", ".netrc", ".pgpass", "tls/cert.p12", "tls/store.pfx", "jvm/keystore.jks",
                       "example.env"):
            self.assertEqual(m[masked].kind, "mask", masked)
        for exempt in (".env.example", ".env.dev", "notes.txt", "schema.sql"):
            self.assertNotIn(exempt, m, exempt)
        self.assertEqual((m[".env"].kind, m[".env"].src), ("bind", os.path.join(self.root, ".env.dev")))

    def test_grantcheck_uses_the_same_tuple(self):
        from agentbox import grantcheck
        self.assertIs(grantcheck.SECRET_FILES, mounts.MASK_FILES)


class GitConfigPathsAreCovered(TempCase):
    """Review item 15 (16 Nov): `.git/config` was read-only, but a `core.hooksPath` or `include.path` ALREADY in
    it (husky's `.husky`, a repo's `.githooks`) named a writable path the owner's git runs or reads from."""

    def setUp(self):
        super().setUp()
        self.root = self.mkdir("proj")
        subprocess.run(["git", "init", "-q", self.root], check=True)

    def cfg(self, key, value):
        subprocess.run(["git", "-C", self.root, "config", key, value], check=True)

    def by_dst(self, p):
        return {os.path.relpath(m.dst, self.root): m for m in p.mounts}

    def test_an_in_grant_hooks_path_is_covered_read_only_and_counts_as_covered(self):
        self.cfg("core.hooksPath", ".husky")
        self.mkdir("proj", ".husky")
        p = mounts.plan(root=self.root)
        m = self.by_dst(p)
        self.assertEqual((m[".husky"].kind, m[".husky"].ro, m[".husky"].src), ("bind", True, os.path.join(self.root, ".husky")))
        self.assertIn(os.path.join(self.root, ".husky"), mounts.covered(p, [self.root]))
        self.assertNotIn(os.path.join(self.root, ".husky"), mounts.hidden(p), "readable, so not hidden from the scan")

    def test_a_missing_hooks_path_is_created_and_covered(self):
        """Otherwise it is the agent's to create, and the owner's next commit runs it."""
        self.cfg("core.hooksPath", "tools/hooks")
        p = mounts.plan(root=self.root)
        self.assertIn(os.path.join(self.root, "tools", "hooks"), p.create_dirs)
        self.assertTrue(self.by_dst(p)["tools/hooks"].ro)
        mounts.prepare(p)
        self.assertTrue(os.path.isdir(os.path.join(self.root, "tools", "hooks")))

    def test_an_include_is_resolved_against_the_config_file_and_covered(self):
        self.cfg("include.path", "../.gitconfig.local")          # relative to .git/, so the root
        self.write("proj/.gitconfig.local", "[user]\n\tname = x\n")
        m = self.by_dst(mounts.plan(root=self.root))
        self.assertEqual((m[".gitconfig.local"].kind, m[".gitconfig.local"].ro), ("bind", True))

    def test_a_missing_include_is_created_empty_and_covered(self):
        self.cfg("include.path", "../local.inc")
        p = mounts.plan(root=self.root)
        self.assertIn(os.path.join(self.root, "local.inc"), p.create_files)
        self.assertTrue(self.by_dst(p)["local.inc"].ro)

    def test_an_included_file_that_sets_hooks_path_is_followed(self):
        self.cfg("include.path", "../extra.inc")
        self.write("proj/extra.inc", "[core]\n\thooksPath = .githooks\n")
        self.mkdir("proj", ".githooks")
        m = self.by_dst(mounts.plan(root=self.root))
        self.assertTrue(m[".githooks"].ro)
        self.assertTrue(m["extra.inc"].ro)

    def test_include_if_and_tilde_paths_are_read(self):
        self.cfg("includeIf.gitdir:/x/.path", "../cond.inc")
        found = mounts.git_config_targets(os.path.join(self.root, ".git"))
        self.assertEqual([(k, t) for _c, k, t in found], [("includeif.gitdir:/x/.path", os.path.join(self.root, "cond.inc"))])
        self.cfg("core.hooksPath", "~/hooks")
        found = dict((k, t) for _c, k, t in mounts.git_config_targets(os.path.join(self.root, ".git")))
        self.assertEqual(found["core.hookspath"], os.path.join(os.path.expanduser("~"), "hooks"))

    def test_a_target_outside_the_grant_or_a_symlink_is_left_to_grantcheck(self):
        outside = self.mkdir("elsewhere")
        self.cfg("core.hooksPath", outside)
        self.cfg("include.path", "../link.inc")
        os.symlink("/etc/hostname", os.path.join(self.root, "link.inc"))
        p = mounts.plan(root=self.root)
        dsts = [m.dst for m in p.mounts]
        self.assertNotIn(outside, dsts)
        self.assertNotIn(os.path.join(self.root, "link.inc"), dsts)
        self.assertEqual(p.create_files, [])

    def test_a_repo_without_these_keys_is_unchanged(self):
        p = mounts.plan(root=self.root)
        self.assertEqual(sorted(os.path.relpath(m.dst, self.root) for m in p.mounts), [".", ".git/config", ".git/hooks"])


class GitConfigThatCannotBeParsed(TempCase):
    """A `core.hooksPath` the launcher cannot read is one it cannot cover (item 15): the plan refuses, as it
    does for an unreadable `.git` file, rather than starting with the hooks path writable."""

    def test_a_bad_config_refuses_the_plan(self):
        root = self.mkdir("proj")
        subprocess.run(["git", "init", "-q", root], check=True)
        with open(os.path.join(root, ".git", "config"), "a") as f:
            f.write("[core\n")
        with self.assertRaises(AgentboxError) as cm:
            mounts.plan(root=root)
        self.assertIn("cannot read this git config", str(cm.exception))


class GitConfigInReadOnlyGrant(TempCase):
    """Read-only root proposal, section 3: a git dir in a READ-ONLY grant gets no covers of its own (nothing
    there is writable), but its config can name a hooks path or include inside a WRITABLE grant. The owner's
    host git, run in the read-only repo, would then run or read what the session wrote there."""

    def setUp(self):
        super().setUp()
        self.root = self.mkdir("proj")
        self.ref = self.mkdir("ref")
        self.rw = self.mkdir("work")
        subprocess.run(["git", "init", "-q", self.ref], check=True)

    def cfg(self, key, value):
        subprocess.run(["git", "-C", self.ref, "config", key, value], check=True)

    def dsts(self, p):
        return {m.dst: m for m in p.mounts}

    def test_a_hooks_path_into_the_root_is_covered_read_only(self):
        hooks = self.mkdir("proj", ".githooks")
        self.cfg("core.hooksPath", hooks)
        m = self.dsts(mounts.plan(root=self.root, data_ro=[self.ref]))
        self.assertEqual((m[hooks].kind, m[hooks].ro, m[hooks].src), ("bind", True, hooks))

    def test_a_hooks_path_into_a_data_rw_grant_is_created_and_covered(self):
        hooks = os.path.join(self.rw, "hooks")
        self.cfg("core.hooksPath", hooks)
        p = mounts.plan(root=self.root, data_ro=[self.ref], data_rw=[self.rw])
        self.assertIn(hooks, p.create_dirs)
        self.assertTrue(self.dsts(p)[hooks].ro)

    def test_an_include_into_the_root_is_covered(self):
        inc = os.path.join(self.root, "local.inc")
        self.cfg("include.path", inc)
        p = mounts.plan(root=self.root, data_ro=[self.ref])
        self.assertIn(inc, p.create_files)
        self.assertTrue(self.dsts(p)[inc].ro)

    def test_no_cover_inside_the_read_only_grant_itself(self):
        self.cfg("core.hooksPath", ".husky")                       # inside ref: read-only already
        self.mkdir("ref", ".husky")
        p = mounts.plan(root=self.root, data_ro=[self.ref])
        self.assertEqual([m.dst for m in p.mounts if mounts.inside(m.dst, self.ref)], [self.ref])
        self.assertEqual((p.create_dirs, p.create_files), ([], []))

    def test_an_unparseable_config_there_refuses_the_plan(self):
        """Decision 19 Nov 2026: the launcher cannot tell whether a config it cannot read names a path in a
        writable grant, so it refuses as it does for a writable grant's config, naming the file."""
        cfg = os.path.join(self.ref, ".git", "config")
        with open(cfg, "a") as f:
            f.write("[core\n")
        with self.assertRaises(AgentboxError) as cm:
            mounts.plan(root=self.root, data_ro=[self.ref])
        self.assertIn(cfg, str(cm.exception))
        self.assertIn("move the repo out of the grant", str(cm.exception))

    @unittest.skipIf(os.getuid() == 0, "root reads a mode-000 file")
    def test_an_unreadable_config_there_refuses_the_plan(self):
        """git exits 1 on a config it cannot open, the same as "no such key", so this read as a clean config."""
        cfg = os.path.join(self.ref, ".git", "config")
        os.chmod(cfg, 0)
        self.addCleanup(os.chmod, cfg, 0o644)
        with self.assertRaises(AgentboxError) as cm:
            mounts.plan(root=self.root, data_ro=[self.ref])
        self.assertIn(cfg, str(cm.exception))
        self.assertIn("make it readable or move the repo out of the grant", str(cm.exception))

    @unittest.skipIf(os.getuid() == 0, "root reads a mode-000 file")
    def test_an_unreadable_config_in_a_writable_grant_refuses_the_plan(self):
        cfg = os.path.join(self.ref, ".git", "config")
        os.chmod(cfg, 0)
        self.addCleanup(os.chmod, cfg, 0o644)
        with self.assertRaises(AgentboxError) as cm:
            mounts.plan(root=self.ref)
        self.assertIn(cfg, str(cm.exception))

    def test_a_worktree_in_the_root_does_not_hide_the_read_only_repos_config(self):
        """Review 23 Nov, #5: a linked worktree in the writable root put the read-only repo's git dirs into the
        writable walk's set, and `g in git_dirs` then skipped the read-only pass, so a hooksPath into the root
        named by the read-only repo's config went uncovered (and real git ran a hook planted there)."""
        hooks = self.mkdir("proj", ".githooks")
        self.cfg("core.hooksPath", hooks)
        subprocess.run(["git", "-C", self.ref, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        subprocess.run(["git", "-C", self.ref, "worktree", "add", "-q", os.path.join(self.root, "wt")], check=True)
        m = self.dsts(mounts.plan(root=self.root, data_ro=[self.ref]))
        self.assertIn(hooks, m)
        self.assertTrue(m[hooks].ro)

    def test_a_checkout_in_the_root_with_its_git_dir_in_the_read_only_grant(self):
        """The same with `--separate-git-dir`: the checkout in the root, its git dir in the read-only grant."""
        sep = os.path.join(self.ref, "sep.git")
        subprocess.run(["git", "init", "-q", "--separate-git-dir", sep, os.path.join(self.root, "co")], check=True)
        hooks = self.mkdir("proj", "hooks2")
        subprocess.run(["git", "--git-dir", sep, "config", "core.hooksPath", hooks], check=True)
        m = self.dsts(mounts.plan(root=self.root, data_ro=[self.ref]))
        self.assertIn(hooks, m)
        self.assertTrue(m[hooks].ro)

    def test_with_no_writable_grant_it_is_not_read(self):
        """A read-only root and nothing writable: there is no path in a writable grant it could name."""
        with open(os.path.join(self.ref, ".git", "config"), "a") as f:
            f.write("[core\n")
        mounts.plan(root=self.ref, code="ro")


class DevSwapMountPoint(TempCase):
    """Item 37: the empty `.env` mount point is created only where we may write, and only as a file."""

    def test_a_read_only_grant_gets_no_created_env_and_a_note(self):
        root, ref = self.mkdir("proj"), self.mkdir("ref")
        self.write("ref/.env.dev", "DEV=1\n")
        p = mounts.plan(root=root, data_ro=[ref])
        self.assertEqual(p.create_files, [])
        self.assertNotIn(os.path.join(ref, ".env"), [m.dst for m in p.mounts])
        self.assertTrue(any("read-only" in n and ".env" in n for n in p.notes), p.notes)
        mounts.prepare(p)
        self.assertFalse(os.path.lexists(os.path.join(ref, ".env")))

    def test_a_read_write_grant_still_gets_its_mount_point(self):
        root = self.mkdir("proj")
        self.write("proj/.env.dev", "DEV=1\n")
        self.assertEqual(mounts.plan(root=root).create_files, [os.path.join(root, ".env")])

    def test_a_directory_at_the_target_is_skipped_with_a_note(self):
        root = self.mkdir("proj")
        self.mkdir("proj", ".env")
        self.write("proj/.env.dev", "DEV=1\n")
        p = mounts.plan(root=root)
        self.assertNotIn(os.path.join(root, ".env"), [m.dst for m in p.mounts])
        self.assertEqual(p.create_files, [])
        self.assertTrue(any("not a regular file" in n for n in p.notes), p.notes)


class MaskedNameMatcherIsOneRegex(unittest.TestCase):
    """16 Nov profile: `_masked` ran fnmatch once per pattern per file, about 1-1.4 s of a 20 000-file grant's
    start. It is one compiled regex now; this pins that it answers exactly what the pattern loop did."""

    NAMES = [".env", ".env.local", ".env.dev", ".env.example", ".env.sample", ".env.template", "prod.env",
             "x.env.bak", ".netrc", ".pgpass", "a.pem", "a.PEM", "id.key", "key", "keys.txt", "c.p12", "c.pfx",
             "s.jks", "env", ".envrc", "a.pem.txt", "notes.md", "", ".", "a\nb.pem", "[x].key", "*.pem"]

    def test_the_regex_answers_what_the_pattern_loop_answered(self):
        import fnmatch
        for n in self.NAMES:
            want = n not in mounts.MASK_EXEMPT and any(fnmatch.fnmatchcase(n, p) for p in mounts.MASK_FILES)
            self.assertEqual(mounts._masked(n), want, repr(n))

    def test_the_gate_asks_the_same_question(self):
        import inspect
        from agentbox import gate
        self.assertIn("_m._masked(fn)", inspect.getsource(gate.Gate.unmasked_secret_under))


def _git(cwd, *args):
    subprocess.run(["git", "-C", cwd, "-c", "user.name=t", "-c", "user.email=t@t", "-c", "core.hooksPath=/dev/null",
                    *args], check=True, capture_output=True)


class HooksPathOfAGitDirNotNamedDotGit(TempCase):
    """Review 21 Nov, #4: a relative `core.hooksPath` runs from the WORK TREE, but a git dir not named `.git` (a
    separate git dir, a submodule's under `.git/modules`) was taken for a bare repo, so the cover went on
    `<gitdir>/.husky` while the owner's git ran `<worktree>/.husky/pre-commit`."""

    def test_a_separate_git_dir(self):
        root = self.mkdir("proj")
        work, gd = os.path.join(root, "w"), os.path.join(self.mkdir("proj", "gd"), "repo.git")
        subprocess.run(["git", "init", "-q", "--separate-git-dir", gd, work], check=True, capture_output=True)
        _git(work, "config", "core.hooksPath", ".husky")
        self.mkdir("proj", "w", ".husky")
        p = mounts.plan(root=root)
        m = {x.dst: x for x in p.mounts}
        self.assertTrue(m[os.path.join(work, ".husky")].ro, sorted(m))
        self.assertNotIn(os.path.join(gd, ".husky"), m)
        self.assertNotIn(os.path.join(gd, ".husky"), p.create_dirs)

    def test_a_submodule(self):
        src, root = self.mkdir("subsrc"), self.mkdir("proj")
        _git(src, "init", "-q")
        self.write("subsrc/a", "a")
        _git(src, "add", "a")
        _git(src, "commit", "-qm", "a")
        _git(root, "init", "-q")
        _git(root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", src, "s")
        sub = os.path.join(root, "s")
        _git(sub, "config", "core.hooksPath", ".husky")
        self.mkdir("proj", "s", ".husky")
        p = mounts.plan(root=root)
        m = {x.dst: x for x in p.mounts}
        self.assertTrue(m[os.path.join(sub, ".husky")].ro, sorted(m))
        self.assertNotIn(os.path.join(root, ".git", "modules", "s", ".husky"), m)


class NestedReadOnlyGrant(TempCase):
    """Review 21 Nov, #7: a data_ro grant inside the read-write root was walked as part of the root too, so the
    root's dev swap gave it a writable `.env` and created that file on the host, inside the read-only grant. A
    nested data grant keeps its own masks (decisions.md, 19 Nov), from its own read-only walk."""

    def test_nothing_writable_or_created_inside_it_and_its_masks_stay(self):
        root = self.mkdir("proj")
        ref = self.mkdir("proj", "ref")
        self.write("proj/ref/.env.dev", "K=v\n")
        self.write("proj/ref/sub/.env", "SECRET=1\n")
        self.write("proj/ref/id.pem", "KEY\n")
        self.write("proj/.env.dev", "K=v\n")
        p = mounts.plan(root=root, data_ro=[ref], swap=mounts.effective_swap(None))
        inside_ref = [m for m in p.mounts if mounts.inside(m.dst, ref)]
        self.assertTrue(all(m.ro or m.kind == "mask" for m in inside_ref), inside_ref)
        self.assertFalse([f for f in p.create_files + p.create_dirs if mounts.inside(f, ref)], p)
        kinds = {os.path.relpath(m.dst, ref): m.kind for m in inside_ref}
        self.assertEqual(kinds.get("sub/.env"), "mask")
        self.assertEqual(kinds.get("id.pem"), "mask")
        # the root's own swap is untouched
        self.assertIn(os.path.join(root, ".env"), [m.dst for m in p.mounts])

    def test_a_repo_inside_it_still_gets_its_hooks_path_in_the_root_covered(self):
        root = self.mkdir("proj")
        ref = self.mkdir("proj", "ref")
        subprocess.run(["git", "init", "-q", ref], check=True)
        hooks = os.path.join(root, ".githooks")
        _git(ref, "config", "core.hooksPath", hooks)
        p = mounts.plan(root=root, data_ro=[ref])
        m = {x.dst: x for x in p.mounts}
        self.assertTrue(m[hooks].ro, sorted(m))
        self.assertNotIn(os.path.join(ref, ".git", "hooks"), p.create_dirs)


class MaskUnderASymlinkedParent(TempCase):
    """Review 21 Nov, #27c: a mask PATH is checked against the grant lexically, so `link/sub` with `link ->
    ../outside` created `outside/sub` on the host."""

    def test_it_is_not_created_outside_the_grant(self):
        root, outside = self.mkdir("proj"), self.mkdir("outside")
        os.symlink("../outside", os.path.join(root, "link"))
        p = mounts.plan(root=root, mask=["link/sub"])
        notes = p.notes
        self.assertFalse([d for d in p.create_dirs if "link" in d], p.create_dirs)
        self.assertNotIn(os.path.join(root, "link", "sub"), [m.dst for m in p.mounts])
        self.assertTrue(any("link/sub" in n and "symlink" in n for n in notes), notes)
        mounts.prepare(p)
        self.assertFalse(os.path.exists(os.path.join(outside, "sub")))

    def test_a_symlink_that_stays_in_the_grant_still_masks(self):
        root = self.mkdir("proj")
        self.mkdir("proj", "real")
        os.symlink("real", os.path.join(root, "link"))
        p = mounts.plan(root=root, mask=["link/sub"])
        self.assertIn(os.path.join(root, "link", "sub"), p.create_dirs)
