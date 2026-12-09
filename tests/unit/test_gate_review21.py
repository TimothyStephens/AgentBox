"""Gate behaviours: continuation comments and ARG scoping in a Containerfile, BuildArgs spelling, a
Containerfile too large to check in full refused, HTTP head tokens and chunk framing, registry detection, post-create checks and the
gate's connection, build-secret and label wiring. The findings are in docs/reviews/2026-11-21-whole-verified.md."""
import io
import json
import tarfile
import tempfile
import unittest
from urllib.parse import parse_qsl, quote, urlsplit

from agentbox import gate, gate_dockerfile, gate_http
from tests.unit.test_gate import FakeGate
from tests.unit.test_review_step5 import Fake, container

FOREIGN = "localhost/foreign"


def images(text, args=None):
    return gate.dockerfile_images(text, args or {})


class ContinuationComments(unittest.TestCase):
    """buildkit skips a comment line and an empty line inside a continuation, and so must the gate: ending the
    instruction there reads the flags on the next line as a new (unknown) instruction that is never checked."""

    def test_comment_inside_a_continuation(self):
        self.assertIn(("COPY", FOREIGN), images(f"FROM alpine\nCOPY \\\n  # from builder\n  --from={FOREIGN} /a /b\n"))

    def test_blank_lines_inside_a_continuation(self):
        for blank in ("", "   ", "\t", "\r"):
            with self.subTest(blank=blank):
                self.assertIn(("COPY", FOREIGN), images(f"FROM alpine\nCOPY \\\n{blank}\n  --from={FOREIGN} /a /b\n"))

    def test_run_mount_after_a_comment(self):
        out = images(f"FROM alpine\nRUN \\\n# the cache\n  --mount=type=bind,from={FOREIGN},target=/x true\n")
        self.assertIn(("RUN", FOREIGN), out)

    def test_continuation_still_ends_at_a_line_without_escape(self):
        self.assertEqual(images("FROM alpine\nRUN a \\\n# c\n\n  b\nFROM busybox\n"),
                         [("FROM", "alpine"), ("FROM", "busybox")])


class ArgScoping(unittest.TestCase):
    """The last global ARG wins for FROM; ARGs declared inside a stage do not reach later FROMs, nor do
    global ARGs reach a stage that does not declare them again; ENV in a stage overrides an ARG; an undeclared
    build arg is not seen (buildkit and buildah alike). An unresolvable reference stays refused."""

    def test_last_global_default_wins(self):
        self.assertEqual(images(f"ARG IMG=alpine\nARG IMG={FOREIGN}\nFROM $IMG\n"), [("FROM", FOREIGN)])

    def test_stage_arg_does_not_feed_a_later_from(self):
        self.assertEqual(images(f"FROM busybox\nARG IMG=alpine\nFROM ${{IMG:-{FOREIGN}}}\n"),
                         [("FROM", "busybox"), ("FROM", FOREIGN)])
        with self.assertRaises(gate.Deny):
            images("FROM busybox\nARG IMG=alpine\nFROM $IMG\n")

    def test_build_arg_overrides_a_declared_global(self):
        self.assertEqual(images("ARG IMG=alpine\nFROM $IMG\n", {"IMG": FOREIGN}), [("FROM", FOREIGN)])

    def test_undeclared_build_arg_is_not_seen_by_from(self):
        self.assertEqual(images(f"FROM ${{IMG:-{FOREIGN}}}\n", {"IMG": "alpine"}), [("FROM", FOREIGN)])

    def test_global_arg_not_redeclared_is_not_seen_in_a_stage(self):
        self.assertIn(("COPY", FOREIGN), images(f"ARG S=alpine\nFROM busybox\nCOPY --from=${{S:-{FOREIGN}}} /a /b\n"))
        self.assertIn(("COPY", "alpine"), images("ARG S=alpine\nFROM busybox\nARG S\nCOPY --from=$S /a /b\n"))
        self.assertIn(("COPY", FOREIGN), images("ARG S=alpine\nFROM busybox\nARG S\nCOPY --from=$S /a /b\n",
                                                {"S": FOREIGN}))

    def test_env_overrides_an_arg_in_the_stage(self):
        self.assertIn(("COPY", FOREIGN), images(f"FROM busybox\nARG S=alpine\nENV S={FOREIGN}\nCOPY --from=$S /a /b\n"))
        self.assertIn(("COPY", FOREIGN), images(f"FROM busybox\nARG S=alpine\nENV S {FOREIGN}\nCOPY --from=$S /a /b\n"))
        self.assertIn(("COPY", FOREIGN), images(f"FROM busybox\nARG S=alpine\nENV\tS\t{FOREIGN}\nCOPY --from=$S /a /b\n"))
        self.assertIn(("COPY", FOREIGN), images(f"FROM busybox AS a\nENV S={FOREIGN}\nFROM a\nARG S=alpine\n"
                                                "COPY --from=$S /a /b\n"), "ENV carries over from the base stage")

    def test_arg_values_are_expanded(self):
        self.assertEqual(images("ARG REG=localhost\nARG IMG=$REG/foreign\nFROM ${IMG}\n"), [("FROM", FOREIGN)])

    def test_buildah_stage_inheritance_is_checked_too(self):
        """buildah (podman's builder) gives a stage the ARGs of the stage it is built FROM; buildkit does not.
        The gate checks what either would use."""
        out = images(f"FROM busybox AS a\nARG S={FOREIGN}\nFROM a\nCOPY --from=${{S:-alpine}} /x /y\n")
        self.assertIn(("COPY", FOREIGN), out)
        self.assertIn(("COPY", "alpine"), out)

    def test_unsupported_expansion_forms_are_refused(self):
        for ref in ("${X:+localhost/foreign}", "${X-alpine}", "${Z:-$Y}", "${X?no}"):
            with self.subTest(ref=ref), self.assertRaises(gate.Deny):
                images(f"ARG X=1\nARG Y=alpine\nFROM {ref}\n")

    def test_unresolvable_reference_still_refused(self):
        with self.assertRaises(gate.Deny):
            images("FROM $NOPE\n")
        with self.assertRaises(gate.Deny):
            images("ARG NOPE\nFROM $NOPE\n")


class BuildArgsSpelling(unittest.TestCase):
    """rewrite_build keeps the args of a non-lowercase `BuildArgs` key, so the build gets the client's args; the
    image check reads the rewritten query, so it checks exactly the args podman gets."""

    def test_rewrite_keeps_the_build_args_the_check_used(self):
        g = Fake()
        args = json.dumps({"IMG": "alpine"})
        out = g.rewrite_build("/v5/libpod/build?t=x&BuildArgs=" + quote(args))
        sent = json.loads(dict(parse_qsl(urlsplit(out).query))["buildargs"])
        self.assertEqual(sent.get("IMG"), "alpine")


class ContainerfileSize(unittest.TestCase):
    """A Containerfile over the gate's limit is refused unread, not cut at the limit: a FROM after 1 MiB of
    padding would otherwise go unchecked."""

    def test_a_containerfile_over_the_limit_is_refused(self):
        seen = []

        class G(gate.Gate):
            def __init__(self):
                pass
            cfg = {}

            def check_image(self, ref, where):
                seen.append(ref)

            def own_short_name(self, ref):
                return None

            def check_context_masks(self, m):
                pass
        cf = ("FROM alpine\n# " + "x" * (1 << 20) + f"\nFROM {FOREIGN}\n").encode()
        with tempfile.NamedTemporaryFile(suffix=".tar") as f:
            with tarfile.open(fileobj=f, mode="w") as t:
                ti = tarfile.TarInfo("Containerfile")
                ti.size = len(cf)
                t.addfile(ti, io.BytesIO(cf))
            f.flush()
            with self.assertRaisesRegex(gate.Deny, "too large"):
                G().check_build_images(f.name, "/build")


class HeadTokens(unittest.TestCase):
    """A header token is matched in full: a trailing newline must not pass (as it does for `$` with match)."""

    def test_trailing_newline_in_a_header_name_refused(self):
        with self.assertRaises(gate.Deny):
            gate_http.parse_head("GET / HTTP/1.1\r\nFoo\n: bar")

    def test_trailing_newline_in_the_method_refused(self):
        with self.assertRaises(gate.Deny):
            gate_http.parse_head("GET\n / HTTP/1.1\r\nHost: d")

    def test_plain_head_still_parses(self):
        self.assertEqual(gate_http.parse_head("GET / HTTP/1.1\r\nHost: d")[3], [("Host", "d")])


class _NoMore:
    def recv(self, n):
        return b""


class Chunks(unittest.TestCase):
    """read_chunked checks the CRLF after a chunk and takes only a plain hex size, not any int(..., 16) spelling."""

    def test_well_formed_chunks_with_an_extension_decode_and_leave_the_rest(self):
        self.assertEqual(gate_http.read_chunked(_NoMore(), b"3\r\nabc\r\na;x=1\r\n0123456789\r\n0\r\n\r\nrest"),
                         (b"abc0123456789", b"rest"))

    def test_missing_crlf_after_a_chunk(self):
        with self.assertRaises(ValueError):
            gate_http.read_chunked(_NoMore(), b"3\r\nabcXY4\r\nwxyz\r\n0\r\n\r\n")

    def test_size_spellings_refused(self):
        for size in (b"-5", b"1_0", b"+3", b"0x3", b" 3 ", b"3 ", b"", b"\xd9\xa3"):
            with self.subTest(size=size), self.assertRaises(ValueError):
                gate_http.read_chunked(_NoMore(), size + b"\r\nabc\r\n0\r\n\r\n")

    def test_spooled_body_refuses_the_same_spellings(self):
        for size in (b"1_0", b"+3", b"0x3", b" 3 "):
            with self.subTest(size=size), self.assertRaises(ValueError):
                gate_http.spool_body(_NoMore(), [("Transfer-Encoding", "chunked")], size + b"\r\nabc\r\n0\r\n\r\n",
                                     io.BytesIO())


class RegistryDetection(unittest.TestCase):
    """One helper for "does this reference name a registry" (gate_dockerfile, gate_images)."""

    def test_has_registry_and_the_name_helpers_agree_on_registry_names(self):
        for ref, want in (("alpine", False), ("library/alpine", False), ("localhost/x", True), ("quay.io/x", True),
                          ("reg:5000/x", True), ("localhost", False), ("a.b", False)):
            with self.subTest(ref=ref):
                self.assertEqual(gate_dockerfile.has_registry(ref), want)
        self.assertEqual(gate.image_name("x"), "localhost/x:latest")
        self.assertEqual(gate.image_name("quay.io/x"), "quay.io/x:latest")
        self.assertEqual(gate.normalize_ref("x/y"), "docker.io/x/y")
        self.assertEqual(gate.normalize_ref("localhost/y"), "localhost/y")


class PostCreateChecks(unittest.TestCase):
    """One stored-doc mutation per post-create check."""

    def doc(self):
        return container("c" * 64)

    def test_each_post_create_check_flags_its_own_mutation(self):
        g = FakeGate()
        cid = "c" * 64
        self.assertEqual(g.container_violations(self.doc()), [])
        cases = (
            (("HostConfig", "Cgroups"), "disabled", "cgroups disabled"),
            (("HostConfig", "OomKillDisable"), True, "OOM killer disabled"),
            (("OCIRuntime",), "/tmp/runc", "OCI runtime"),
            (("ConmonPidFile",), "/tmp/conmon.pid", "conmon PID file"),
            (("HostConfig", "LogConfig"), {"Path": "/home/vmuser/.bashrc"}, "log path"),
            (("Config", "HealthLogDestination"), "/home/vmuser/x", "health log destination"),
            (("Config", "HealthcheckOnFailureAction"), "restart", "health check restart"),
            (("Config", "Secrets"), [{"Name": "s"}], "podman secrets"),
            (("HostConfig", "VolumesFrom"), ["other"], "volumes from"),
            (("HostConfig", "MemorySwap"), -1, "swap"),
            (("Rootfs",), "/home/vmuser", "root filesystem"),
            (("HostConfig", "Sysctls"), {"kernel.shm_rmid_forced": "1"}, "sysctl"),
        )
        for path, value, what in cases:
            doc = self.doc()
            d = doc
            for k in path[:-1]:
                d = d.setdefault(k, {})
            d[path[-1]] = value
            with self.subTest(path=path):
                bad = g.container_violations(doc)
                self.assertTrue(any(what in v for v in bad), bad)
        ok = self.doc()
        ok["ConmonPidFile"] = f"/run/user/1000/containers/overlay-containers/{cid}/userdata/conmon.pid"
        ok["HostConfig"]["LogConfig"] = {"Path": f"/home/u/.local/share/containers/{cid}/userdata/ctr.log"}
        ok["Config"]["HealthLogDestination"] = "local"
        ok["OCIRuntime"] = "crun"
        self.assertEqual(g.container_violations(ok), [])


class GateWiring(unittest.TestCase):
    """The connection slots, build-secret spellings and label stamping."""

    def test_the_129th_connection_gets_no_slot_and_releases_are_bounded(self):
        self.assertEqual(gate.MAX_CONNECTIONS, 128)
        g = FakeGate()
        for _ in range(128):
            self.assertTrue(g.slots.acquire(blocking=False))
        self.assertFalse(g.slots.acquire(blocking=False), "the 129th connection gets a slot")
        with self.assertRaises(ValueError):          # bounded: a release without an acquire is a bug, not a slot
            for _ in range(129):
                g.slots.release()

    def test_env_build_secrets_refused_in_both_spellings(self):
        for item in ("id=s,type=env", "id=s,type = env", "id=s,env=HOME", "id=s,ENV=HOME", "id=s,TYPE=env"):
            with self.subTest(item=item), self.assertRaises(gate.Deny):
                gate.Gate.check_build_secrets(json.dumps([item]))
        gate.Gate.check_build_secrets(json.dumps(["id=s,type=file,src=podman-build-secret-1"]))

    def test_the_gates_labels_win_over_the_clients(self):
        g = FakeGate()
        out = g.stamp({"agentbox.session": "abt-other-1", "agentbox": "0", gate.DEV_OWNER: "abt-other-1",
                       "agentbox.role": "holder", "app": "web"})
        self.assertEqual(out["agentbox.session"], "abt-s-1")
        self.assertEqual(out["agentbox"], "1")
        self.assertEqual(out[gate.DEV_OWNER], "abt-s-1")
        self.assertEqual(out["agentbox.role"], "dev")
        self.assertEqual(out["app"], "web")


if __name__ == "__main__":
    unittest.main()
