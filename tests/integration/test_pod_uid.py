"""The `ab project init pod` image runs as UID 1000 and can write both of its named volumes, /data and /state.

The Containerfile creates /data and /state owned by 1000:1000 before `USER 1000`; a new, empty named volume
should take the owner of the folder it is mounted over (podman copies it up). Checked three ways, each on
fresh volumes, with the template's hardening (read-only root, tmpfs /tmp, no capabilities, no-new-privileges):
  * A: plain podman on the host (`podman build` + `podman run`);
  * B: the dev stack (compose.dev.yaml) in a dev-tier session, through the gate;
  * C: the live stack through `ab deploy`.
If a write fails, the test prints what `id` and `ls -ldn` showed; the fix is not a chown step until Tim says so
(docs/decisions.md, "15 Dec 2026: the pod template runs as UID 1000").
"""
import json
import os
import socket
import subprocess
import time
import unittest
import urllib.request

from agentbox import config, egress, session

from . import harness

ENV = None
NAME = f"poduid-{harness.RUN}"
ROOT = None
PY = "docker.io/library/python:3.15.3-slim"
BASE_IMAGE = "localhost/agentbox-base:latest"
LAN = PORT = None
# Prints the uid, the owner of both mounts, and WROTE only if both writes succeed.
PROBE = "id -u; ls -ldn /data /state; touch /data/w && touch /state/w && echo WROTE"


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def git(*args):
    return subprocess.run(["git", "-C", ROOT, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def setUpModule():
    global ENV, ROOT, LAN, PORT
    for img in ("localhost/agentbox-omp:latest", BASE_IMAGE, PY):
        if harness.podman("image", "exists", img).returncode != 0:
            p = harness.podman("pull", "-q", img, timeout=600) if not img.startswith("localhost/") else None
            if p is None or p.returncode != 0:
                raise unittest.SkipTest(f"{img} not present")
    addrs = sorted(a for a in egress.host_addresses() if ":" not in a and not a.startswith("127."))
    if not addrs:
        raise unittest.SkipTest("no IPv4 address of this host to deploy on")
    LAN, PORT = addrs[0], _free_port()
    ENV = harness.Env()
    repos = os.path.join(harness.BASE, "repos")
    os.makedirs(repos, exist_ok=True)
    ENV.env["AB_REPOS_DIR"] = repos
    ENV.ab("project", "init", "pod", NAME, check=True)
    ROOT = os.path.join(repos, NAME)
    live = os.path.join(ROOT, "compose.yaml")
    with open(live) as f:
        text = f.read()
    with open(live, "w") as f:
        f.write(text.replace('"8000:8000"', f'"{PORT}:8000"'))
    git("commit", "-qam", "deploy on the test port")
    print(f"\n[itest run {harness.RUN}: pod template as UID 1000]")


def tearDownModule():
    try:
        if ENV is not None:
            ENV.ab("deploy", NAME, "--down", "--yes")
        for c in json.loads(harness.podman("ps", "-a", "--format", "json", "--filter",
                                           f"label=agentbox.deploy={NAME}").stdout or "[]"):
            harness.podman("rm", "-f", "-t", "0", c["Id"])
        for v in harness.listing("volume", "ls", "--format", "{{.Name}}").split():
            if v.startswith(f"{NAME}_") or v.startswith(f"abt-{harness.RUN}-uid"):
                harness.podman("volume", "rm", "-f", v)
        for img in harness.listing("images", "--format", "{{.Repository}}:{{.Tag}}",
                                   "--filter", f"reference=*{NAME}*").split():
            harness.podman("rmi", "-f", img)
        harness.podman("rmi", "-f", f"localhost/abt-{harness.RUN}-uidimg")
    finally:
        harness.cleanup()


class A_PlainPodman(unittest.TestCase):
    def test_the_image_writes_both_fresh_volumes_as_uid_1000(self):
        img = f"localhost/abt-{harness.RUN}-uidimg"
        b = harness.podman("build", "--label", harness.LABEL, "-t", img, ROOT, timeout=900)
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        for v in ("data", "state"):
            harness.podman("volume", "create", "--label", harness.LABEL, f"abt-{harness.RUN}-uid{v}")
        p = harness.podman("run", "--rm", "--label", harness.LABEL, "--read-only", "--tmpfs", "/tmp",
                           "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                           "-v", f"abt-{harness.RUN}-uiddata:/data", "-v", f"abt-{harness.RUN}-uidstate:/state",
                           img, "sh", "-c", PROBE, timeout=300)
        print(p.stdout + p.stderr)
        self.assertTrue(p.stdout.startswith("1000\n"), p.stdout)
        self.assertIn("WROTE", p.stdout, "both fresh named volumes are writable by UID 1000")


class B_DevStackInASession(unittest.TestCase):
    def test_the_dev_stack_writes_both_volumes_as_uid_1000(self):
        script = f"""
cd {ROOT}
c={NAME}-dev
podman pull -q {PY} >/dev/null 2>&1; echo PULL=$?
podman-compose -p $c -f compose.dev.yaml up -d --build > /tmp/up.out 2>&1; echo UP=$?; tail -20 /tmp/up.out
for i in $(seq 1 30); do curl -fs -m 3 http://web.dns.podman:8000/healthz >/dev/null && break; sleep 2; done
echo "HEALTHZ=$(curl -s -o /dev/null -w '%{{http_code}}' -m 3 http://web.dns.podman:8000/healthz)"
podman exec ${{c}}_web_1 sh -c '{PROBE}' 2>&1 | sed 's/^/PROBE| /'
podman-compose -p $c -f compose.dev.yaml down > /dev/null 2>&1; echo DOWN=$?
"""
        keys = ("AB_CONFIG_DIR", "AB_DATA_DIR", "AB_RUN_DIR")
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update({k: ENV.env[k] for k in keys})
        try:
            from tests import ompfake
            ompfake.build(ENV.cfg)
            s = config.load()
            sess = session.make_session(s, "omp", session.load_project(s, NAME), warn=lambda m: None)
            sess.prepare()
            p = sess.run_captured(["bash", "-c", script], timeout=1800)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        out = p.stdout
        print(f"\n{out[-5000:]}\n{p.stderr[-1500:]}")
        for step in ("PULL=0", "UP=0", "HEALTHZ=200", "DOWN=0"):
            self.assertIn(step, out)
        self.assertIn("PROBE| 1000\n", out)
        self.assertIn("PROBE| WROTE", out, "both session volumes are writable by UID 1000")


class C_AbDeploy(unittest.TestCase):
    def test_the_deployed_stack_writes_both_volumes_as_uid_1000(self):
        p, master = ENV.ab_pty("deploy", NAME, "--lan", f"{LAN}:{PORT}")
        out = ENV.drain(master, until="[y/N]", timeout=300)
        if "[y/N]" in out:
            os.write(master, b"y\n")
        end = time.time() + 900
        while p.poll() is None and time.time() < end:
            out += ENV.drain(master, timeout=5)
        out += ENV.drain(master, timeout=2)
        os.close(master)
        self.assertEqual(p.returncode, 0, out)

        def healthz():
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            try:
                with opener.open(f"http://{LAN}:{PORT}/healthz", timeout=5) as r:
                    return r.status
            except OSError:
                return None
        self.assertEqual(harness.wait_for(healthz, timeout=90), 200)
        live = json.loads(harness.podman("ps", "--format", "json", "--filter",
                                         f"label=agentbox.deploy={NAME}").stdout or "[]")
        self.assertEqual(len(live), 1, live)
        e = harness.podman("exec", live[0]["Id"], "sh", "-c", PROBE)
        print(e.stdout + e.stderr)
        self.assertTrue(e.stdout.startswith("1000\n"), e.stdout)
        self.assertIn("WROTE", e.stdout, "both deployed volumes are writable by UID 1000")


if __name__ == "__main__":
    unittest.main()
