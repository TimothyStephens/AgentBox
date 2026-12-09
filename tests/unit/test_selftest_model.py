"""The local model (another machine, may be off): its selftest line is SKIP with a reason when it does not answer
from the host, and a real check when it does. See docs/decisions.md, "2026-10-01 · The local model selftest
line is SKIP when the model is off"."""
import unittest

from agentbox.selftest import runner

from .helpers import SettingsCase


def build(model_live):
    b = runner.Builder()
    runner.network_cases(b, "locked", model=("192.0.2.2", 8080), lan_targets=["192.0.2.10:8088"], model_domains=[],
                         live=lambda h, p: model_live if h == "192.0.2.2" else True)
    return b


class ModelLine(unittest.TestCase):
    LABEL = "proxied local model http://192.0.2.2:8080/v1/models allowed"

    def result(self, model_live):
        b = build(model_live)
        return [r for r in runner.score(b.cases, "__done__\n") if r.label == self.LABEL]

    def test_unreachable_model_is_a_skip_with_a_reason(self):
        [r] = self.result(False)
        self.assertEqual(r.verdict, "SKIP")
        self.assertIn("not answering from the host", r.detail)

    def test_reachable_model_is_checked(self):
        [r] = self.result(True)
        self.assertEqual(r.verdict, "FAIL", "no probe answer: the line is a real check, not a skip")


if __name__ == "__main__":
    unittest.main()


class EgressDiagnostics(unittest.TestCase):
    """No retries: a failed proxied check records the proxy's log lines for its host, the DNS answer and the
    time taken, so the next occurrence of the flake can be diagnosed. See docs/decisions.md, "2026-10-02 ·
    Selftest egress failures are diagnosed, not retried (Tim)"."""

    def test_failed_proxied_check_is_diagnosed(self):
        b = build(True)
        ids = {c.label: c.id for c in b.cases}
        pypi = ids["proxied CONNECT pypi.org:443 refused (locked)"]
        ex = ids["proxied CONNECT example.com:443 refused (locked)"]
        out = f"{pypi} 000 20013ms\n{ex} 403 4ms\n__done__ ok\n"
        results = runner.score(b.cases, out)
        by = {r.label: r for r in results}
        self.assertEqual(by["proxied CONNECT pypi.org:443 refused (locked)"].detail, "000 after 20013ms")
        self.assertEqual(by["proxied CONNECT example.com:443 refused (locked)"].verdict, "PASS")
        log = "1759400000.123 20001 10.89.3.5 TCP_TUNNEL/000 0 CONNECT pypi.org:443 - HIER_NONE/- -\nother line\n"
        found = runner.diagnose_proxied_failures(b.cases, results, log, resolve=lambda h: ["151.101.0.223"])
        [(label, text)] = [(lb, t) for lb, t in found if "pypi.org" in lb]
        self.assertIn("TCP_TUNNEL/000", text)
        self.assertIn("151.101.0.223", text)
        self.assertIn("20013ms", text)
        r = by["proxied CONNECT pypi.org:443 refused (locked)"]
        self.assertIn("dns 151.101.0.223", r.detail)
        self.assertIn("proxy log for pypi.org: 1759400000.123 20001 10.89.3.5 TCP_TUNNEL/000", r.detail)

    def test_targets(self):
        b = build(True)
        targets = {runner.proxied_target(c) for c in b.cases} - {None}
        self.assertTrue({"pypi.org", "example.com", "192.0.2.2", "::ffff:192.0.2.10", "2606:4700:4700::1111"} <= targets,
                        targets)


class CliVersionLine(unittest.TestCase):
    """Every Result needs a detail: a labelled image (truthy cli_ver) must PASS, not crash."""

    def test_pass_when_version_present(self):
        from agentbox import selftest
        r = selftest.cli_version_result("claude", "2.1.266 (Claude Code)")
        self.assertEqual((r.label, r.verdict), ("claude CLI version", "PASS"))
        self.assertEqual(r.detail, "2.1.266 (Claude Code)")

    def test_skip_when_no_label(self):
        from agentbox import selftest
        r = selftest.cli_version_result("omp", "")
        self.assertEqual((r.label, r.verdict), ("omp CLI version", "SKIP"))
        self.assertIn("make omp-image", r.detail)


class GrepTree(unittest.TestCase):
    """The host-side token search reads only regular files under the state, backups and logs: a FIFO there
    (no writer) would block it forever."""

    def test_a_fifo_is_skipped_and_regular_files_are_still_searched(self):
        import os
        import tempfile
        import threading
        from agentbox import selftest
        d = tempfile.mkdtemp(prefix="abt-unit-")
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        os.mkfifo(os.path.join(d, "pipe"))
        with open(os.path.join(d, "hit.txt"), "w") as f:
            f.write("xx tok-123 yy")
        box = []
        t = threading.Thread(target=lambda: box.append(selftest._grep_tree(d, b"tok-123")), daemon=True)
        t.start()
        t.join(5)
        self.assertTrue(box, "_grep_tree blocked on the FIFO")
        self.assertEqual(box[0], [os.path.join(d, "hit.txt")])


class ProbeProtocol(unittest.TestCase):
    """Each probe argument travels base64-encoded (no spaces, no shell metacharacters) and probe.sh decodes it,
    so a path with a space is one argument, not two that probe the wrong path. Runs probe.sh locally on ops
    that need no network."""

    def test_a_path_with_a_space_reaches_the_op_whole(self):
        import os
        import shutil
        import subprocess
        import tempfile
        d = tempfile.mkdtemp(prefix="abt-unit-")
        self.addCleanup(lambda: shutil.rmtree(d, ignore_errors=True))
        sub = os.path.join(d, "dir with space")
        os.mkdir(sub)
        target = os.path.join(sub, "file name.txt")
        b = runner.Builder()
        b.add("write", [target], "write into a spaced path", runner.expect("ok"))
        b.add("exists", [target], "the spaced path exists afterwards", runner.expect("yes"))
        b.add("size", [target], "its size is 0", runner.expect("0"))
        b.add("exists", [os.path.join(d, "dir")], "no file was made at the first word", runner.expect("no"))
        for line in b.script().splitlines():
            self.assertNotIn(d, line, "arguments are encoded, not sent raw")
        p = subprocess.run(["bash", runner.PROBE], input=b.script(), capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        results = runner.score(b.cases, p.stdout)
        self.assertEqual([(r.label, r.verdict) for r in results if r.verdict != "PASS"], [], p.stdout)
        self.assertTrue(os.path.isfile(target))


class CanaryLine(unittest.TestCase):
    """With podman access on, the cross-project cases are a guarantee of the design (design.md
    Selftest: every guarantee is checked). A canary that could not be made is a FAIL, not a SKIP that exits 0."""

    def test_missing_canary_fails(self):
        from agentbox import selftest
        r = selftest.canary_result(None)
        self.assertEqual((r.label, r.verdict), ("canary container in another project", "FAIL"))
        self.assertIn(selftest.CANARY_IMAGE, r.detail)

    def test_present_canary_is_no_line(self):
        from agentbox import selftest
        self.assertIsNone(selftest.canary_result("ab-x-canary"))


class UnconfiguredHost(unittest.TestCase):
    """model_host and lan_targets have no committed default (they are the user's network): with them
    unset the selftest says so instead of probing an empty host, and the missing LAN cases are a FAIL."""

    def results(self, **kw):
        b = runner.Builder()
        runner.network_cases(b, "locked", model=kw.get("model", ("", 8080)), lan_targets=kw.get("lan", []),
                             model_domains=[], live=lambda h, p: True)
        return runner.score(b.cases, "__done__\n")

    def test_no_model_host_is_a_skip_naming_the_setting_and_nothing_probes_an_empty_host(self):
        rs = self.results(lan=["192.0.2.10:8080"])
        [m] = [r for r in rs if "local model" in r.label]
        self.assertEqual(m.verdict, "SKIP")
        self.assertIn("model_host", m.detail)
        self.assertFalse([r for r in rs if r.label.startswith(("proxied :", "direct :"))])

    def test_no_lan_targets_is_a_fail_naming_the_setting(self):
        rs = self.results(model=("192.0.2.2", 8080))
        [m] = [r for r in rs if r.label == "proxied LAN targets refused"]
        self.assertEqual(m.verdict, "FAIL")
        self.assertIn("lan_targets", m.detail)


class SessionSnapshot(unittest.TestCase):
    """The backup check takes the path backup.snapshot returned to the session, not a name re-derived with a
    local-time floor (which fails across a DST change). An old `<stamp>-proj10`, or an earlier snapshot of a
    reused name, never counts, since neither is that path."""

    def setUp(self):
        import os
        import shutil
        import tempfile
        self.d = tempfile.mkdtemp(prefix="abt-unit-")
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        self.mk = lambda n: os.mkdir(os.path.join(self.d, n)) or os.path.join(self.d, n)

    def sess(self, path):
        import types
        return types.SimpleNamespace(name="proj1", started=0, snapshot_path=path)

    def test_the_sessions_own_snapshot_counts_whatever_its_stamp(self):
        from agentbox import selftest
        # stamped an hour before the session "started": what a DST fall-back does to a local-time name
        path = self.mk("20261025-020500-proj1")
        self.assertEqual(selftest._session_snapshot(self.sess(path)), path)

    def test_other_snapshots_do_not_count(self):
        from agentbox import selftest
        self.mk("20261121-100000-proj10")
        self.mk("20261121-100000-proj1")
        self.assertIsNone(selftest._session_snapshot(self.sess(None)))

    def test_a_snapshot_removed_since_does_not_count(self):
        import os
        from agentbox import selftest
        self.assertIsNone(selftest._session_snapshot(self.sess(os.path.join(self.d, "gone"))))


class HostChecks(unittest.TestCase):
    """host_checks, end to end over a stub session: the backup verdict comes from the session's own snapshot
    path (a `-proj10` or older `-proj1` snapshot beside it does not count), leftovers fail the teardown
    check, and a token value on disk or in the output fails the leak check."""

    def setUp(self):
        import os
        import shutil
        import tempfile
        import types
        self.d = tempfile.mkdtemp(prefix="abt-unit-")
        self.addCleanup(lambda: shutil.rmtree(self.d, ignore_errors=True))
        j = lambda *a: os.path.join(self.d, *a)
        self.backups = j("backups", "proj1")
        for n in ("20261121-100000-proj10", "20261121-090000-proj1"):
            os.makedirs(os.path.join(self.backups, n))
        for d in ("state", "data/logs", "run"):
            os.makedirs(j(d))
        with open(j("token"), "w") as f:
            f.write("abt-fake-token-123\n")
        self.settings = types.SimpleNamespace(project_backups_dir=lambda name: self.backups,
                                              labels={"agentbox": "1"}, data_dir=j("data"),
                                              session_run_dir=lambda name: j("run"))
        self.leftovers = {"container": [], "network": []}
        podman = types.SimpleNamespace(ids=lambda kind, labels: list(self.leftovers[kind]))
        self.sess = types.SimpleNamespace(project=types.SimpleNamespace(name="proj1"), name="ab-proj1-1",
                                          snapshot_path=None, podman=podman, state_dir=j("state"),
                                          secret_files=lambda: [j("token")])

    def verdicts(self, output=""):
        from agentbox import selftest
        return {r.label: (r.verdict, r.detail) for r in selftest.host_checks(self.sess, self.settings, output)}

    def test_only_the_sessions_own_snapshot_counts(self):
        import os
        self.assertEqual(self.verdicts()["pre-session backup exists"][0], "FAIL")
        own = os.path.join(self.backups, "20261121-100500-proj1")
        os.mkdir(own)
        self.sess.snapshot_path = own
        self.assertEqual(self.verdicts()["pre-session backup exists"], ("PASS", own))

    def test_leftovers_and_leaks_fail(self):
        import os
        v = self.verdicts()
        self.assertEqual(v["session torn down"][0], "PASS")
        leak = "model token and keys not on disk (state, backups, logs) or in output"
        self.assertEqual(v[leak][0], "PASS")
        self.leftovers["network"] = ["ab-proj1-1-net"]
        with open(os.path.join(self.d, "data", "logs", "ab.log"), "w") as f:
            f.write("oops abt-fake-token-123\n")
        v = self.verdicts(output="abt-fake-token-123")
        self.assertEqual(v["session torn down"], ("FAIL", "ab-proj1-1-net"))
        self.assertEqual(v[leak][0], "FAIL")
        self.assertIn("ab.log", v[leak][1])
        self.assertIn("selftest output", v[leak][1])


class SessionRecordsItsSnapshot(SettingsCase):
    def test_prepare_records_the_path_backup_snapshot_returned(self):
        import os
        from agentbox import session
        self.token()
        self.project("p1")
        s = session.make_session(self.settings, "claude", session.load_project(self.settings, "p1"),
                                 warn=lambda m: None)
        self.assertIsNone(s.snapshot_path)
        s.prepare()
        self.addCleanup(s.teardown)
        self.assertTrue(s.snapshot_path and os.path.isdir(s.snapshot_path), s.snapshot_path)
        self.assertEqual(os.path.dirname(s.snapshot_path), self.settings.project_backups_dir("p1"))

