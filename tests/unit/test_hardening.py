import unittest

from agentbox import config, hardening
from agentbox.errors import AgentboxError

S = config.Settings(config_dir="/c", data_dir="/d", run_dir="/r", podman="podman", values=dict(config.DEFAULTS))


def base(extra=()):
    return hardening.fixed_flags(S, cgroup_parent="agentbox.slice") + list(extra) + ["img"]


# The session's one empty mask file, as `session.py` emits it. `/dev/null` used to be accepted here too,
# from before step 5 -- a character device in the project tree broke rootless builds -- and these tests were
# the only thing that reached that branch, so they drive the live path now (D-E8).
MASK = "/r/sessions/s/mask-empty"


def audit(argv, **kw):
    kw.setdefault("allowed_mount_srcs", ["/proj", "/r/sessions/s"])
    kw.setdefault("allowed_mount_dsts", ["/proj"])
    kw.setdefault("networks", ["sess-int"])
    kw.setdefault("mask_file", MASK)
    return hardening.audit(argv, **kw)


class HardeningTest(unittest.TestCase):
    def test_fixed_flags(self):
        f = hardening.fixed_flags(S, cgroup_parent="agentbox.slice")
        for want in ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--userns=keep-id",
                     "--memory=4g", "--memory-swap=4g", "--cpus=3", "--pids-limit=4096",
                     "--oom-score-adj=500", "--cgroup-parent=agentbox.slice", "--http-proxy=false"):
            self.assertIn(want, f)
        self.assertNotIn("--cgroup-parent=", " ".join(hardening.fixed_flags(S, cgroup_parent="")))

    def test_clean_argv_passes(self):
        self.assertTrue(audit(base(["--mount=type=bind,src=/proj,dst=/proj", "--network=sess-int",
                                    f"--mount=type=bind,src={MASK},dst=/proj/.env,ro",
                                    "--mount=type=tmpfs,dst=/proj/secrets,notmpcopyup"])))

    def test_the_agent_container_must_be_on_a_session_network(self):
        """`--network=none` used to be waved through, for the base Session that had no network. There is
        one kind of session now (D-E9, 5 Nov), so the agent container's network IS a session network and
        anything else -- including a tighter one that arrived by another route -- is refused. It reads as a
        loosening only if you forget that the session network is where the proxy and the gate are."""
        for net in ("none", "sess-egr", "bridge"):
            with self.subTest(net=net), self.assertRaises(AgentboxError) as cm:
                audit(base([f"--network={net}"]))
            self.assertIn("is not a session network", str(cm.exception))

    def test_forbidden(self):
        for bad in ("--privileged", "--privileged=true", "--cap-add=NET_ADMIN", "--cap-add", "--network=host",
                    "--network=container:x", "--net=bridge", "--pid=host", "--ipc=host", "--uts=host",
                    "--security-opt=seccomp=unconfined", "--security-opt=apparmor=unconfined",
                    "--security-opt=label=disable", "--device=/dev/fuse", "-v", "--volume=/:/h",
                    "--publish=8080:80", "-p", "-P", "--pod=live", "--volumes-from=x", "--userns=host",
                    "--env-host", "--env-file=/x", "--group-add=keep-groups",
                    "--mount=type=bind,src=/home,dst=/h", "--mount=type=volume,src=v,dst=/v",
                    f"--mount=type=bind,src={MASK},dst=/proj/.env",     # a mask must be read-only
                    "--mount=type=bind,src=/proj,dst=/p,bind-propagation=shared",
                    "--tmpfs=/etc:rw,notmpcopyup", "--mount=type=tmpfs,dst=/proj/secrets", "--tmpfs=/tmp:rw", "--mount=type=bind,src=/proj/../etc,dst=/e"):
            with self.assertRaises(AgentboxError, msg=bad):
                audit(base([bad]))

    def test_mount_source_type_and_propagation_refused_with_an_allowed_destination(self):
        """E1/T1: the existing forbidden cases use a destination outside the grants, so the destination
        check refuses first and the source/type/propagation checks are never reached. Here the destination
        is allowed (under /proj), so each of those checks is what bites."""
        # bind source outside the grants
        with self.assertRaises(AgentboxError) as e:
            audit(base(["--mount=type=bind,src=/etc,dst=/proj/p"]))
        self.assertIn("outside the session's grants", str(e.exception))
        # a non-bind, non-tmpfs mount type
        with self.assertRaises(AgentboxError) as e:
            audit(base(["--mount=type=volume,src=v,dst=/proj/v"]))
        self.assertIn("mount type", str(e.exception))
        # a disallowed mount option on an otherwise-allowed bind
        for opt in ("propagation=rshared", "bind-propagation=shared", "relabel=shared"):
            with self.subTest(opt=opt), self.assertRaises(AgentboxError) as e:
                audit(base([f"--mount=type=bind,src=/proj,dst=/proj/p,{opt}"]))
            self.assertIn("not allowed", str(e.exception))
        # the same bind without those options passes (proves it is the option, not the dst, that bit)
        self.assertTrue(audit(base(["--mount=type=bind,src=/proj,dst=/proj/p,ro"])))

    def test_required(self):
        for drop in ("--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--userns=keep-id",
                     "--memory=4g", "--pids-limit=4096", "--oom-score-adj=500", "--http-proxy=false"):
            argv = [a for a in base() if a != drop]
            with self.assertRaises(AgentboxError, msg=drop):
                audit(argv)

    def test_session_network_allowed(self):
        audit(base(["--network=sess-int"]))
        with self.assertRaises(AgentboxError):
            audit(base(["--network=podman"]))


class RequiredFlagsWin(unittest.TestCase):
    """Review 21 Nov, #16: the audit used to check that each required flag was PRESENT, not that it won. podman
    takes the last value of a repeated flag, so a second, weaker value after the fixed ones undid them."""

    def test_a_second_weaker_value_of_a_required_flag_is_refused(self):
        for bad in ("--read-only=false", "--read-only=true", "--pids-limit=-1", "--pids-limit=0",
                    "--pids-limit=lots", "--cap-drop=NONE", "--cap-drop=NET_RAW", "--memory-swap=-1",
                    "--memory-swap=8g", "--memory=64g", "--oom-score-adj=-1000", "--oom-score-adj=x",
                    "--http-proxy=true", "--http-proxy", "--read-only-tmpfs=true", "--read-only-tmpfs",
                    "--userns=keep-id:uid=0", "--security-opt=no-new-privileges=false"):
            with self.subTest(bad=bad), self.assertRaises(AgentboxError):
                audit(base([bad]))

    def test_options_that_undo_the_posture_are_refused(self):
        for bad in ("--user=root", "--user", "-u", "-u=0", "--oom-kill-disable", "--oom-kill-disable=true",
                    "--runtime=runc", "--runtime", "--cgroups=disabled", "--cgroups=no-conmon",
                    "--annotation=run.oci.keep_original_groups=1", "--annotation=run.oci.systemd.subgroup=x",
                    "--systemd=always", "--systemd=true", "--cap-add=ALL", "-ePATH=/x"):
            with self.subTest(bad=bad), self.assertRaises(AgentboxError):
                audit(base([bad]))

    def test_every_required_flag_is_required(self):
        """Each entry of the required lists has a test that bites if it is dropped from the list."""
        for drop in ("--memory-swap=4g", "--read-only-tmpfs=false", "--cap-drop=ALL", "--read-only",
                     "--security-opt=no-new-privileges", "--userns=keep-id", "--http-proxy=false",
                     "--memory=4g", "--pids-limit=4096", "--oom-score-adj=500"):
            argv = [a for a in base() if a != drop]
            self.assertEqual(len(argv), len(base()) - 1, drop)
            with self.subTest(drop=drop), self.assertRaises(AgentboxError):
                audit(argv)

    def test_the_fixed_flags_themselves_pass(self):
        self.assertTrue(audit(base()))
        self.assertTrue(audit(base(["--label=a=b", "--interactive", "--tty", "--init", "--workdir=/proj",
                                    "--annotation=org.example=1", "--entrypoint=/bin/sh"])))


class ImagePosition(unittest.TestCase):
    """Review 21 Nov, #17: the audit stopped at the first argument without a dash and took it for the image, so
    `--label x --privileged img` hid `--privileged` after a bare value. The image is the last element now, and
    everything before it must be an `--option[=value]`."""

    def test_a_flag_after_a_bare_value_is_refused(self):
        for argv in (["--label", "x", "--privileged"], ["--label", "x"], ["--name", "n", "--user=root"]):
            with self.subTest(argv=argv), self.assertRaises(AgentboxError):
                audit(hardening.fixed_flags(S, cgroup_parent="") + argv + ["img"])

    def test_the_image_must_not_look_like_an_option(self):
        with self.assertRaises(AgentboxError):
            audit(hardening.fixed_flags(S, cgroup_parent="") + ["--init"])
        with self.assertRaises(AgentboxError):
            audit([])


class MaskFile(unittest.TestCase):
    """Step 5: masks are read-only binds of one empty file (a /dev/null character device in the tree broke
    rootless builds of the project directory). A writable mount of that file is refused."""

    def argv(self, mount):
        return ["--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only", "--userns=keep-id",
                "--http-proxy=false", "--read-only-tmpfs=false",
                "--pids-limit=1", "--memory=1g", "--memory-swap=1g", "--oom-score-adj=1", mount, "img"]

    def test_mask_must_be_read_only(self):
        from agentbox import hardening
        from agentbox.errors import AgentboxError
        ok = self.argv("--mount=type=bind,src=/run/s/mask-empty,dst=/proj/.env,ro")
        hardening.audit(ok, allowed_mount_srcs=["/run/s"], allowed_mount_dsts=["/proj"], networks=[],
                        mask_file="/run/s/mask-empty")
        bad = self.argv("--mount=type=bind,src=/run/s/mask-empty,dst=/proj/.env")
        with self.assertRaises(AgentboxError):
            hardening.audit(bad, allowed_mount_srcs=["/run/s"], allowed_mount_dsts=["/proj"], networks=[],
                            mask_file="/run/s/mask-empty")


class DevShm(unittest.TestCase):
    """30 Nov 2026: `--read-only` with `--read-only-tmpfs=false` left podman's /dev/shm read-only, and Python's
    multiprocessing (Lock, Queue, Pool) failed with EROFS in every session. The fixed flags now mount a small
    writable tmpfs there, and the audit accepts that one spec and no other /dev tmpfs."""

    def test_fixed_flags_mount_a_capped_noexec_shm(self):
        f = hardening.fixed_flags(S, cgroup_parent="")
        shm = [o for o in f if o.startswith("--tmpfs=/dev/shm:")]
        self.assertEqual(len(shm), 1, f)
        opts = shm[0].split(":", 1)[1].split(",")
        for want in ("rw", "nosuid", "nodev", "noexec", "size=64m", "notmpcopyup"):
            self.assertIn(want, opts)
        self.assertTrue(audit(base()))

    def test_only_the_fixed_shm_spec_passes(self):
        for bad in ("--tmpfs=/dev/shm:rw,nosuid,nodev,size=64m,notmpcopyup",          # executable
                    "--tmpfs=/dev/shm:rw,nosuid,nodev,noexec,size=8g,notmpcopyup",     # larger
                    "--tmpfs=/dev/shm:rw,notmpcopyup", "--tmpfs=/dev/shm",
                    "--tmpfs=/dev/mqueue:rw,nosuid,nodev,noexec,size=64m,notmpcopyup",
                    "--tmpfs=/dev:rw,nosuid,noexec,notmpcopyup"):
            with self.subTest(bad=bad), self.assertRaises(AgentboxError):
                audit(base([bad]))


if __name__ == "__main__":
    unittest.main()
