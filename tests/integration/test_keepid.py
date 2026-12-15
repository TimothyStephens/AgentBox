"""`userns_mode: keep-id` through podman-compose in a dev-tier session, on real podman and the real gate.

The building-a-pod skill (agentbox-skills) says only the host-type user namespace modes are refused (`host`,
`path`, `container`, `ns`: gate.NS_REFUSED); `keep-id` is not on that list. This runs it: one service with
`userns_mode: keep-id` must start, run as a non-root user, and be removed by `down`. A refusal shows in the
gate log printed below; if this fails, the skill's section 5 must say keep-id is refused.
"""
import os
import unittest

from agentbox import config, session

from . import harness

ENV = None
COMPOSE = f"abt-{harness.RUN}-kid"
BUSYBOX = "docker.io/library/busybox:1.36"
FILES = {
    "compose.yml": f"""services:
  kid:
    image: {BUSYBOX}
    userns_mode: keep-id
    command: ["sh", "-c", "echo UID_IN=$$(id -u); sleep 600"]
    labels:
      - agentbox-test=1
""",
}

SCRIPT = f"""
cd {{root}}
c={COMPOSE}
step() {{ name=$1; shift; out=$("$@" 2>&1); rc=$?; echo "$name=$rc"; [ $rc -ne 0 ] && echo "$out" | tail -15 | sed "s/^/  $name| /"; return 0; }}
step PULL podman pull -q {BUSYBOX}
step UP podman-compose -p $c up -d
for i in $(seq 1 20); do podman logs ${{c}}_kid_1 2>/dev/null | grep -q UID_IN && break; sleep 1; done
podman logs ${{c}}_kid_1 2>&1 | grep UID_IN
echo "USERNS=$(podman inspect --format '{{{{.HostConfig.UsernsMode}}}}' ${{c}}_kid_1 2>&1)"
step DOWN podman-compose -p $c down
echo "PS_AFTER=$(podman ps -a --format '{{{{.Names}}}}' | tr '\\n' ' ')"
"""


def setUpModule():
    global ENV
    for img in ("localhost/agentbox-omp:latest", BUSYBOX):
        if harness.podman("image", "exists", img).returncode != 0:
            p = harness.podman("pull", "-q", img, timeout=600) if not img.startswith("localhost/") else None
            if p is None or p.returncode != 0:
                raise unittest.SkipTest(f"{img} not present")
    ENV = harness.Env()
    from tests import ompfake
    ompfake.build(ENV.cfg)
    root = ENV.make_project("kid", preset="python", extra=["--podman", "dev"], secrets_files=False)
    for rel, text in FILES.items():
        with open(os.path.join(root, rel), "w") as f:
            f.write(text)
    print(f"\n[itest run {harness.RUN}: keep-id through podman-compose]")


def tearDownModule():
    harness.cleanup()


class KeepId(unittest.TestCase):
    def test_a_keep_id_service_starts_in_a_session(self):
        keys = ("AB_CONFIG_DIR", "AB_DATA_DIR", "AB_RUN_DIR")
        old = {k: os.environ.get(k) for k in keys}
        os.environ.update({k: ENV.env[k] for k in keys})
        try:
            s = config.load()
            sess = session.make_session(s, "omp", session.load_project(s, "kid"), warn=lambda m: None)
            sess.prepare()
            root = os.path.join(ENV.projects, "kid")
            p = sess.run_captured(["bash", "-c", SCRIPT.replace("{root}", root)], timeout=900)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        out = p.stdout
        print(f"\n{out[-4000:]}\n{p.stderr[-1500:]}")
        for fn in os.listdir(os.path.join(ENV.data, "logs")):
            if fn.endswith("-gate.log"):
                denies = [l for l in open(os.path.join(ENV.data, "logs", fn)) if '"deny"' in l or '"error"' in l]
                if denies:
                    print("gate refusals:\n  " + "  ".join(denies[-15:]))
        for step in ("PULL", "UP", "DOWN"):
            self.assertIn(f"{step}=0", out, f"step {step}")
        self.assertRegex(out, r"UID_IN=[1-9]\d*\n", "keep-id runs as the session's own (non-root) user")
        self.assertIn("USERNS=keep-id", out)
        self.assertRegex(out, r"PS_AFTER=\s*\n", "compose down removed it")

    def test_z_nothing_left(self):
        self.assertEqual(harness.leftovers(), [])


if __name__ == "__main__":
    unittest.main()
