"""`ab project init <template> <n>`: scaffold a new project whose layout passes grantcheck with no override,
by construction. The safe shape is the only thing this can make:

  * real secrets live in `.env` (0600, gitignored) and are MASKED in sessions; the agent sees the committed
    fake twin `.env.dev` AS `.env`;
  * live data lives in a podman NAMED VOLUME (`<name>_data`), outside the repo tree, so a repo-level `rm` or
    `git clean` cannot take it, and no session is ever granted it;
  * `AGENTS.md` states the ENFORCED reality, not rules the agent must choose to obey.

After writing the tree it runs `ab project add --preset {build|script}` itself (`pods`/`python` are kept as
aliases of those two), so the project is registered and grant-checked the moment it exists. A freshly-init'd
project with no override flags starts a session with zero warnings and zero overrides (tests assert exactly
that). `ab project init` shares its override flags (--preset, --egress, --data-ro, ...) with `ab project add`/`set`
(agentbox/cli_project.py's `_add_project_setting_args`), so a project can be fully configured at init time too.

The templates never put live data in `./data`. A project that keeps it there anyway can opt in with the
project setting `data_bind = on` (`--data-bind on`, here as on `add`/`set`; docs/decisions.md, "19 Nov 2026: the
trusted opt-outs, `data_env` and `data_bind` (Tim)"): `./data` is then
visible and WRITABLE to the agent, not a grantcheck finding, and left out of the per-session snapshot. That is
only for an agent the user trusts. The per-session rsync snapshot is NOT a data backup (same disk, only as
fresh as the last session start), so `./data` is the user's to back up; `ab project show` and every session
start say so.
"""
import os
import subprocess

from . import registry
from .errors import AgentboxError
from .session import git_user

TEMPLATES = ("pod", "python", "job")
PRESET = {"pod": "build", "python": "script", "job": "build"}
# The ONLY scaffold files a user template dir may replace: documentation, never .env/.env.dev, the masks,
# the compose/data-volume structure or anything else that keeps a fresh project grantcheck-clean. Any other
# file in the template dir is ignored, so the safe layout always comes from the built-in constants.
OVERRIDABLE = ("AGENTS.md", "README.md")

_AGENTS = """\
# {name}

This project runs in an agentbox sandbox. These are enforced outside your control, not requests:
- .env is masked; you see .env.dev as .env. Do not try to read real secrets — you can't, and the
  values you see are fake. Real runs against live credentials happen outside this sandbox.
- {data_line}
{stack_lines}- Network egress is limited; the "agentbox sandbox" section names the mode and what it reaches.
Workflow: develop against dev/fixtures/; the human captures real samples and verifies live on the host.
agentbox injects your real egress mode, data layout and limits at the start of each session — read the
"agentbox sandbox" section it adds for the authoritative, live description of this environment.
"""

# What AGENTS.md says about the containers of each template (none for python), after the data line.
_AGENTS_STACK = {
    "pod": "- You may build, run and test the dev stack (compose.dev.yaml) freely; it only affects this project.\n"
           "- compose.yaml is the LIVE stack: the user deploys it with `ab deploy` from a reviewed commit. Keep it\n"
           "  to the rules in the session notes (\"Deploying this project with `ab deploy`\");\n"
           "  `/run/agentbox/bin/deploy-check` checks it.\n"
           "- Kinds as made (building-a-pod skill): service, HTTP API, browser pages; add any your change brings\n"
           "  (e.g. stores state).\n",
    "python": "",
    "job": "- This is a job: it runs once and exits. Kinds as made (building-a-pod skill): job;\n"
           "  add any your change brings (e.g. calls a model). On the owner's machine its scheduler starts it,\n"
           "  never `ab deploy` (which would keep restarting it), with host folders over /data/in and /data/out\n"
           "  from compose.host.yaml:\n"
           "  `podman-compose -p {name} -f compose.yaml -f compose.host.yaml run --rm job`\n"
           "- Here, run compose.yaml alone on the sample input (compose.host.yaml's host paths are refused here):\n"
           "  `podman pull docker.io/library/python:3.15.3-slim`\n"
           "  `podman-compose -p {name}-dev -f compose.yaml build`\n"
           "  `podman-compose -p {name}-dev -f compose.yaml run --rm -v \"$PWD/dev/fixtures/in:/data/in:ro\" job`\n"
           "  then the outputs: `podman-compose -p {name}-dev -f compose.yaml run --rm job sh -c 'ls -l /data/out'`\n"
           "- Tests: python3 -m unittest discover -s tests (from the project root, in the session).\n",
}

_AGENTS_DATA = {
    "pod": "the {name}_data and {name}_state volumes hold live data and are unreachable to you. Develop against\n"
           "  dev/fixtures/, never live data or live credentials.\n"
           "- compose.dev.yaml is compose.yaml without `ports:`; change both together "
           "(tests/test_compose_dev.py checks it).\n"
           "- app/main.py already has the login (pages, APP_PASSWORD, session cookie), the API key check\n"
           "  (/api/, X-API-Key, APP_API_KEY) and /healthz: build on them, do not rewrite them.\n"
           "- Tests: python3 -m unittest discover -s tests (from the project root, in the session).",
    "python": "live data and live credentials are unreachable to you. Develop against dev/fixtures/,\n"
              "  never live data.",
    "job": "the live inputs and outputs (host folders from compose.host.yaml) are unreachable to you.\n"
           "  Develop against dev/fixtures/in/, never live data or live credentials.",
}

_GITIGNORE = ".env\ndev/fixtures/private/\n"

_ENV_REAL = """\
# Real secrets. 0600, gitignored, and MASKED in agentbox sessions: the agent never sees these values.
# Fill them in on the host; they are used only for live/deploy runs outside the sandbox.
{body}"""

_ENV_DEV = """\
# Fake dev twin of .env, committed. In agentbox sessions this is what the agent sees AS .env.
# Dummy secrets only, each value starting dev-dummy- -- never a real secret. Every name here must also be in
# the real .env; settings with a working default stay out.
{body}"""

_ENV_KEYS = {
    "pod": [("APP_PASSWORD", "change-me-to-the-login-password", "dev-dummy-login-password"),
            ("APP_API_KEY", "change-me-to-a-real-key", "dev-dummy-api-key"),
            ("APP_SECRET_KEY", "change-me-to-a-real-secret", "dev-dummy-app-secret-key")],
    "job": [("JOB_API_TOKEN", "change-me-to-a-real-token", "dev-dummy-api-token")],
    "python": [("APP_SECRET_KEY", "change-me-to-a-real-secret", "dev-dummy-app-secret-key"),
               ("API_TOKEN", "change-me", "dev-dummy-api-token"),
               # A setting, not a secret, so not in .env.dev (every value there is a dev-dummy- secret): the
               # code defaults to ./dev/data, and the real path lives only in the masked .env.
               ("DATA_DIR", "/var/lib/change-me/data", None)],
}

# The stack, written once: compose.yaml (the live stack `ab deploy` runs) adds `ports:`, compose.dev.yaml (what a
# session runs; the dev gate refuses published ports) is the same file without them. The scaffold's
# tests/test_compose_dev.py fails on any other difference. See docs/decisions.md, "15 Dec 2026: the pod
# template's dev stack is the live stack without ports".
_COMPOSE_BODY = """\
services:
  web:
    build: .
    env_file: .env      # in a session, .env shows .env.dev
{ports}    volumes:
      - data:/data      # podman-compose names it <project>_data (the compose project's prefix)
      - state:/state    # databases (SQLite) and app config; /data is for bulk data
    restart: always   # rootless podman-restart.service starts only `always` containers at boot
    read_only: true                       # the image's own files cannot change; write to /data or /tmp
    tmpfs: [/tmp]
    security_opt: [no-new-privileges:true]
    cap_drop: [ALL]
    mem_limit: 256m
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
volumes:
  data:
  state:
"""

_COMPOSE_LIVE_HEAD = """\
# Live stack. Runs on the host via `ab deploy`, never inside an agentbox session.
# Live data is a NAMED VOLUME ({name}_data) outside the repo tree, so a repo-level rm or
# `git clean` cannot take it, and no agent session is ever granted it. Config from the real .env.
# compose.dev.yaml must stay this file without `ports:` (tests/test_compose_dev.py): change both.
"""

_COMPOSE_DEV_HEAD = """\
# Dev stack: compose.yaml without `ports:` (tests/test_compose_dev.py checks it; change both together).
# Build and run it freely inside an agentbox session, under its own project name; reach it at
# http://web.dns.podman:8000. From a session: podman-compose -p {name}-dev -f compose.dev.yaml up -d --build
"""


def _compose(name, live):
    """compose.yaml (`live`) or compose.dev.yaml: one body, the live one with its published port."""
    head = (_COMPOSE_LIVE_HEAD if live else _COMPOSE_DEV_HEAD).format(name=name)
    return head + _COMPOSE_BODY.format(ports='    ports:\n      - "8000:8000"\n' if live else "")


_COMPOSE_DEV_CHECK = r'''"""compose.dev.yaml (what an agentbox session runs) must be compose.yaml (what deploys) without `ports:`.

Run from the project root: python3 -m unittest discover -s tests. Needs PyYAML (the agentbox images have it).
On a failure, make the same change in both files; only `ports:` may differ.
"""
import os
import unittest

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name):
    with open(os.path.join(ROOT, name)) as f:
        return yaml.safe_load(f)


def _without_ports(doc):
    for service in (doc.get("services") or {}).values():
        (service or {}).pop("ports", None)
    return doc


class DevStack(unittest.TestCase):
    def test_the_dev_stack_is_the_live_stack_without_ports(self):
        live, dev = _without_ports(_load("compose.yaml")), _load("compose.dev.yaml")
        self.assertEqual(dev, live, "compose.dev.yaml differs from compose.yaml in more than `ports:`; make the "
                                    "same change in both")


if __name__ == "__main__":
    unittest.main()
'''

_CONTAINERFILE = """\
FROM docker.io/library/python:3.15.3-slim
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY app/ ./app/
# Made here, owned by the app's user: a new named volume mounted over a folder takes that folder's owner.
RUN mkdir -p /data /state && chown 1000:1000 /data /state
USER 1000
ENV PORT=8000
CMD ["python", "-m", "app.main"]
"""

_APP_POD = r'''"""Web app skeleton: browser pages behind a login, a JSON API behind X-API-Key, and an open /healthz.

Settings come from environment variables with working defaults. Each secret comes from NAME, or from the
file named by NAME_FILE; the app exits naming any that is missing. In an agentbox session `.env` shows
`.env.dev`, whose values are dummies. Replace the pages and the API with the real app; keep the login, the key
check and /healthz.

  APP_PASSWORD    the password the login form checks (for people; never the API key)
  APP_API_KEY     the X-API-Key every /api/ request must send (for programs)
  APP_SECRET_KEY  signs the session cookie

Settings: PORT (8000), SESSION_HOURS (12), STATE_DIR (/state), DATA_DIR (/data); tests point the folders at a
temporary one.
"""
import hashlib
import hmac
import http.server
import json
import os
import signal
import sys
import time
import urllib.parse

PORT = int(os.environ.get("PORT", "8000"))
SESSION_HOURS = int(os.environ.get("SESSION_HOURS", "12"))
STATE_DIR = os.environ.get("STATE_DIR", "/state")     # databases (SQLite) and app config
DATA_DIR = os.environ.get("DATA_DIR", "/data")        # bulk files
COOKIE = "session"
MAX_FORM = 64 * 1024

LOGIN_PAGE = """<!doctype html>
<title>Log in</title>
<form method="post" action="/login">
  <label>Password <input type="password" name="password" autofocus required></label>
  <button>Log in</button>
</form>
{error}"""

HOME_PAGE = """<!doctype html>
<title>app</title>
<p>Logged in. Replace this page with the real one.</p>
<form method="post" action="/logout"><button>Log out</button></form>"""


def secret(name):
    """The secret NAME, or the contents of the file named by NAME_FILE. Exits naming it when neither is set."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        with open(path) as f:
            value = f.read().strip()
    else:
        value = os.environ.get(name, "")
    if not value:
        sys.exit(f"missing secret {name}: set {name} or {name}_FILE")
    return value


def session_token(key, expires):
    """A cookie value that proves a login until `expires` (Unix time): the time and its HMAC under `key`."""
    sig = hmac.new(key.encode(), str(expires).encode(), hashlib.sha256).hexdigest()
    return f"{expires}.{sig}"


def session_valid(key, token, now=None):
    """Is `token` one session_token made under `key` that has not expired?"""
    expires, _, sig = token.partition(".")
    if not expires.isdigit():
        return False
    good = session_token(key, int(expires)).partition(".")[2]
    return hmac.compare_digest(sig.encode(), good.encode()) and int(expires) > (now or time.time())


def same(given, expected):
    """Constant-time comparison of two strings (any characters)."""
    return hmac.compare_digest(given.encode(), expected.encode())


class Handler(http.server.BaseHTTPRequestHandler):
    keys = {}       # filled at start: password, api, session

    def reply(self, code, body="", ctype="text/html; charset=utf-8", headers=()):
        data = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def json(self, code, obj):
        self.reply(code, json.dumps(obj), "application/json")

    def path_only(self):
        return urllib.parse.urlsplit(self.path).path

    def logged_in(self):
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE and session_valid(self.keys["session"], value):
                return True
        return False

    def cookie(self, value, max_age):
        attrs = [f"{COOKIE}={value}", "Path=/", f"Max-Age={max_age}", "HttpOnly", "SameSite=Strict"]
        # The app speaks plain HTTP; HTTPS ends at a proxy in front of it, which says so in this header.
        if self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            attrs.append("Secure")
        return "; ".join(attrs)

    def api(self, method, path):
        if not same(self.headers.get("X-API-Key", ""), self.keys["api"]):
            return self.json(401, {"error": "send the API key in X-API-Key"})
        if method == "GET" and path == "/api/status":
            return self.json(200, {"ok": True})
        return self.json(404, {"error": "not found"})

    def do_GET(self):
        path = self.path_only()
        if path == "/healthz":
            return self.reply(200, "ok\n", "text/plain")
        if path.startswith("/api/"):
            return self.api("GET", path)
        if path == "/login":
            return self.reply(200, LOGIN_PAGE.format(error=""))
        if not self.logged_in():
            return self.reply(303, headers=[("Location", "/login")])
        if path == "/":
            return self.reply(200, HOME_PAGE)
        return self.reply(404, "not found\n", "text/plain")

    def do_POST(self):
        # Every change is a POST: with the SameSite=Strict cookie, another site cannot make one for the user.
        path = self.path_only()
        if path.startswith("/api/"):
            return self.api("POST", path)
        length = min(int(self.headers.get("Content-Length") or 0), MAX_FORM)
        form = urllib.parse.parse_qs(self.rfile.read(length).decode(errors="replace"))
        if path == "/login":
            if not same((form.get("password") or [""])[0], self.keys["password"]):
                return self.reply(401, LOGIN_PAGE.format(error="<p>Wrong password.</p>"))
            expires = int(time.time()) + SESSION_HOURS * 3600
            return self.reply(303, headers=[("Location", "/"), ("Set-Cookie", self.cookie(
                session_token(self.keys["session"], expires), SESSION_HOURS * 3600))])
        if path == "/logout":
            return self.reply(303, headers=[("Location", "/login"), ("Set-Cookie", self.cookie("", 0))])
        if not self.logged_in():
            return self.reply(303, headers=[("Location", "/login")])
        return self.reply(404, "not found\n", "text/plain")


def _stop(signum, frame):
    # PID 1 in a container gets no default SIGTERM action: without this, `podman stop` waits 10 s and SIGKILLs.
    raise SystemExit(0)


def main():
    Handler.keys = {"password": secret("APP_PASSWORD"), "api": secret("APP_API_KEY"),
                    "session": secret("APP_SECRET_KEY")}
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    with http.server.ThreadingHTTPServer(("0.0.0.0", PORT), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
'''

_TEST_POD = r'''"""The app's login, API key and health check. Run from the project root: python3 -m unittest discover -s tests

Starts app/main.py as a process on a free port with test secrets, the way the container runs it.
"""
import os
import socket
import subprocess
import sys
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECRETS = {"APP_PASSWORD": "test-password", "APP_API_KEY": "test-api-key", "APP_SECRET_KEY": "test-secret"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(env):
    port = free_port()
    proc = subprocess.Popen([sys.executable, "-m", "app.main"], cwd=ROOT, env={**env, "PORT": str(port)},
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return proc, f"http://127.0.0.1:{port}"


def request(url, data=None, headers=None):
    """(status, headers, body) without following redirects or raising on 4xx."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode() if data is not None else None,
                                 headers=headers or {})
    try:
        with OPENER.open(req, timeout=5) as r:
            return r.status, r.headers, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


class App(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
        cls.proc, cls.base = start({**env, **SECRETS})
        deadline = time.monotonic() + 10
        while True:
            try:
                if request(cls.base + "/healthz")[0] == 200:
                    break
            except OSError:
                pass
            if time.monotonic() > deadline or cls.proc.poll() is not None:
                raise RuntimeError("the app did not start: " + (cls.proc.stderr.read() if cls.proc.poll() else ""))
            time.sleep(0.05)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=5)
        cls.proc.stdout.close()
        cls.proc.stderr.close()

    def login(self, headers=None):
        return request(self.base + "/login", {"password": SECRETS["APP_PASSWORD"]}, headers)

    def test_healthz_needs_nothing(self):
        self.assertEqual(request(self.base + "/healthz")[0], 200)

    def test_pages_send_a_stranger_to_the_login(self):
        status, headers, _ = request(self.base + "/")
        self.assertEqual((status, headers["Location"]), (303, "/login"))

    def test_a_wrong_password_and_the_api_key_do_not_log_in(self):
        for password in ("wrong", SECRETS["APP_API_KEY"]):
            with self.subTest(password=password):
                status, headers, _ = request(self.base + "/login", {"password": password})
                self.assertEqual(status, 401)
                self.assertIsNone(headers["Set-Cookie"])

    def test_the_session_cookie_is_httponly_and_samesite_strict_and_opens_the_pages(self):
        status, headers, _ = self.login()
        self.assertEqual(status, 303)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertNotIn("Secure", cookie, "plain HTTP: a Secure cookie would never be sent back")
        status, _, body = request(self.base + "/", headers={"Cookie": cookie.split(";")[0]})
        self.assertEqual(status, 200)
        self.assertIn("Logged in", body)

    def test_behind_an_https_proxy_the_cookie_is_secure(self):
        self.assertIn("Secure", self.login({"X-Forwarded-Proto": "https"})[1]["Set-Cookie"])

    def test_a_forged_or_expired_cookie_does_not_open_the_pages(self):
        for value in ("1.abc", "9999999999.abc", "nonsense"):
            with self.subTest(value=value):
                self.assertEqual(request(self.base + "/", headers={"Cookie": f"session={value}"})[0], 303)

    def test_the_api_needs_the_key_not_the_login(self):
        self.assertEqual(request(self.base + "/api/status")[0], 401)
        cookie = self.login()[1]["Set-Cookie"].split(";")[0]
        self.assertEqual(request(self.base + "/api/status", headers={"Cookie": cookie})[0], 401)
        self.assertEqual(request(self.base + "/api/status", headers={"X-API-Key": "wrong"})[0], 401)
        self.assertEqual(request(self.base + "/api/status", headers={"X-API-Key": SECRETS["APP_API_KEY"]})[0], 200)


class Secrets(unittest.TestCase):
    def test_a_missing_secret_stops_the_app_with_its_name(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
        proc, _ = start({**env, "APP_API_KEY": "k", "APP_SECRET_KEY": "s"})
        _out, err = proc.communicate(timeout=10)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("APP_PASSWORD", err)

    def test_a_secret_can_come_from_a_file(self):
        import tempfile
        env = {k: v for k, v in os.environ.items() if not k.startswith("APP_")}
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("from-a-file\n")
        self.addCleanup(os.unlink, f.name)
        proc, base = start({**env, "APP_PASSWORD_FILE": f.name, "APP_API_KEY": "k", "APP_SECRET_KEY": "s"})
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    status, headers, _ = request(base + "/login", {"password": "from-a-file"})
                    break
                except OSError:
                    time.sleep(0.05)
            self.assertEqual(status, 303)
        finally:
            proc.terminate()
            proc.communicate(timeout=5)


if __name__ == "__main__":
    unittest.main()
'''

_COMPOSE_JOB = """\
# A job: runs once and exits (building-a-pod, kind: job). Its scheduler starts it, e.g. a systemd timer on the
# host running:  podman-compose -p {name} -f compose.yaml -f compose.host.yaml run --rm job
# No restart policy, health check or published ports: none of them mean anything for a run that ends. Never
# deployed with `ab deploy`, which keeps every service running and would start it again and again.
services:
  job:
    build: .
    env_file: .env      # in a session, .env shows .env.dev
    volumes:
      - data:/data      # inputs in /data/in, outputs in /data/out; podman-compose names it <project>_data
    read_only: true                       # the image's own files cannot change; write to /data or /tmp
    tmpfs: [/tmp]
    security_opt: [no-new-privileges:true]
    cap_drop: [ALL]
    mem_limit: 256m
volumes:
  data:
"""

_COMPOSE_JOB_HOST = """\
# Host-only override, for the owner's machine: host folders over the job's inputs and outputs, so files can be
# dropped in and results picked up. The scheduler adds it with a second -f:
#   podman-compose -p {name} -f compose.yaml -f compose.host.yaml run --rm job
# Change the two paths to your folders. The job runs as UID 1000 in the container; under rootless podman, let it
# write the output folder once with:  podman unshare chown 1000:1000 <output folder>
# Never used in an agentbox session: host paths are refused there.
services:
  job:
    volumes:
      - /srv/{name}/in:/data/in:ro
      - /srv/{name}/out:/data/out
"""

_CONTAINERFILE_JOB = """\
FROM docker.io/library/python:3.15.3-slim
ENV PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY app/ ./app/
# Made here, owned by the job's user: a new named volume mounted over a folder takes that folder's owner.
RUN mkdir -p /data && chown 1000:1000 /data
USER 1000
CMD ["python", "-m", "app.main"]
"""

_APP_JOB = r'''"""Job skeleton: runs once, then exits. Replace the work in `process` with the real job.

Reads every *.txt in IN_DIR and writes OUT_DIR/<name>.count holding its line count. Safe to run twice: an
output that already has the right content is left alone. Reports what it did on stdout, one line per input and
a total; exits 1 if any input failed, 2 if IN_DIR is missing.

Settings (environment variables, with working defaults):
  IN_DIR   where the inputs are (default /data/in)
  OUT_DIR  where the outputs go (default /data/out)
Secrets come from NAME, or from the file named by NAME_FILE; the job exits naming any that is missing:
  JOB_API_TOKEN  an example: the token for a service the job would call. If the job calls none, delete it here,
                 in .env, .env.dev and the README.
"""
import os
import sys

IN_DIR = os.environ.get("IN_DIR", "/data/in")
OUT_DIR = os.environ.get("OUT_DIR", "/data/out")


def secret(name):
    """The secret NAME, or the contents of the file named by NAME_FILE. Exits naming it when neither is set."""
    path = os.environ.get(f"{name}_FILE")
    if path:
        with open(path) as f:
            value = f.read().strip()
    else:
        value = os.environ.get(name, "")
    if not value:
        sys.exit(f"missing secret {name}: set {name} or {name}_FILE")
    return value


def process(text):
    """The job's work on one input: its line count."""
    return f"{len(text.splitlines())}\n"


def write_if_changed(path, content):
    """Write `content` to `path` atomically unless it already holds it. Returns True if it wrote."""
    try:
        with open(path) as f:
            if f.read() == content:
                return False
    except FileNotFoundError:
        pass
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(content)
    os.replace(tmp, path)
    return True


def main():
    secret("JOB_API_TOKEN")
    if not os.path.isdir(IN_DIR):
        print(f"no input folder {IN_DIR}", file=sys.stderr)
        return 2
    os.makedirs(OUT_DIR, exist_ok=True)
    counts = {"wrote": 0, "unchanged": 0, "failed": 0}
    for name in sorted(os.listdir(IN_DIR)):
        if not name.endswith(".txt"):
            continue
        try:
            with open(os.path.join(IN_DIR, name)) as f:
                result = process(f.read())
            what = "wrote" if write_if_changed(os.path.join(OUT_DIR, name + ".count"), result) else "unchanged"
        except (OSError, UnicodeDecodeError) as e:
            print(f"{name}: failed: {e}", file=sys.stderr)
            what = "failed"
        counts[what] += 1
        print(f"{name}: {what}")
    print(f"done: {counts['wrote']} written, {counts['unchanged']} unchanged, {counts['failed']} failed")
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
'''

_TEST_JOB = r'''"""The job's contract. Run from the project root: python3 -m unittest discover -s tests

Runs app/main.py as a process, the way the container runs it, on copies of dev/fixtures/in.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(in_dir, out_dir, **extra):
    env = {k: v for k, v in os.environ.items() if k not in ("JOB_API_TOKEN", "JOB_API_TOKEN_FILE")}
    env.update({"IN_DIR": in_dir, "OUT_DIR": out_dir, "JOB_API_TOKEN": "test-token", **extra})
    return subprocess.run([sys.executable, "-m", "app.main"], cwd=ROOT, env=env, capture_output=True, text=True)


def snapshot(folder):
    out = {}
    for name in sorted(os.listdir(folder)):
        with open(os.path.join(folder, name)) as f:
            out[name] = (f.read(), os.stat(os.path.join(folder, name)).st_mtime_ns)
    return out


class Job(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.inp = os.path.join(self.tmp, "in")
        self.out = os.path.join(self.tmp, "out")
        shutil.copytree(os.path.join(ROOT, "dev", "fixtures", "in"), self.inp)

    def test_a_run_reports_what_it_did_and_exits_0(self):
        p = run(self.inp, self.out)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("done: 1 written, 0 unchanged, 0 failed", p.stdout)

    def test_a_second_run_on_the_same_input_changes_nothing(self):
        run(self.inp, self.out)
        before = snapshot(self.out)
        p = run(self.inp, self.out)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("done: 0 written, 1 unchanged, 0 failed", p.stdout)
        self.assertEqual(snapshot(self.out), before, "same files, same contents, not rewritten")

    def test_a_failed_input_makes_the_exit_code_non_zero(self):
        with open(os.path.join(self.inp, "broken.txt"), "wb") as f:
            f.write(b"\xff\xfe not text")
        p = run(self.inp, self.out)
        self.assertEqual(p.returncode, 1)
        self.assertIn("broken.txt: failed", p.stderr)

    def test_a_missing_input_folder_or_secret_stops_it(self):
        self.assertEqual(run(os.path.join(self.tmp, "nope"), self.out).returncode, 2)
        p = run(self.inp, self.out, JOB_API_TOKEN="")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("JOB_API_TOKEN", p.stderr)


if __name__ == "__main__":
    unittest.main()
'''

_APP_PY = '''\
"""Minimal library/CLI skeleton. Replace with the real code.

The data path comes from the environment (DATA_DIR), never hardcoded: in a session it is unset and the
default, ./dev/data (fake data in the repo), applies; the real path lives only in the masked .env and is used
outside the sandbox. There is no ./data in the repo tree.
"""
import os


def data_dir() -> str:
    """Where this app reads and writes its data. Set by DATA_DIR; falls back to the dev corpus."""
    return os.environ.get("DATA_DIR", "./dev/data")


def greet(name: str) -> str:
    return f"hello, {name}"


if __name__ == "__main__":
    print(greet("world"))
    print(f"data dir: {data_dir()}")
'''

_TEST_PY = '''\
import os

from app.main import data_dir, greet


def test_greet():
    assert greet("world") == "hello, world"


def test_data_dir_comes_from_env():
    os.environ["DATA_DIR"] = "/tmp/example-data"
    try:
        assert data_dir() == "/tmp/example-data"
    finally:
        del os.environ["DATA_DIR"]
'''

_README = """\
# {name}

Scaffolded by `ab project init {template}`. It runs as an agentbox session (the agent) and, for the `pod`
and `job` templates, as containers on the host (you: a stack via `ab deploy`, or a job via its scheduler).

## The cycle

**Capture** — real samples go in `dev/fixtures/` (and private ones in `dev/fixtures/private/`, which is
gitignored). The agent develops against these, never against live data.

**Develop** — start a session (`ab session start <agent> {name}`). Inside it the agent{dev_stack}
tests against `dev/fixtures/`, and commits. It sees `.env.dev` as `.env`; the real `.env` is masked.

**Verify** — you run against live credentials and live data on the host, outside the sandbox.{deploy}

## Kinds, ports, settings and secrets

{facts}
## What the agent cannot see

- The real `.env` (masked; the agent sees the fake `.env.dev`).
- {data_doc}

## Backups

- `git`{upstream_doc} backs up the CODE only.
- `.env` is gitignored and never leaves the host.
- {data_backup}
"""


# The README's "Kinds, ports, settings and secrets" section (building-a-pod, "Before you finish"). Keep it current
# when the app changes.
_README_FACTS = {
    "pod": "- Kinds: service, HTTP API, browser pages.\n"
           "- Port: 8000 in the container, published as 8000 in compose.yaml.\n"
           "- Settings: PORT (8000), SESSION_HOURS (12), STATE_DIR (/state), DATA_DIR (/data).\n"
           "- Secrets (in .env; dummies in .env.dev): APP_PASSWORD (the login), APP_API_KEY (X-API-Key for /api/),\n"
           "  APP_SECRET_KEY (signs the session cookie).\n",
    "job": "- Kind: job (runs once and exits).\n"
           "- Ports: none.\n"
           "- Settings: IN_DIR (/data/in), OUT_DIR (/data/out).\n"
           "- Secrets (in .env; dummies in .env.dev): JOB_API_TOKEN (an example; delete it if the job calls no\n"
           "  service).\n",
    "python": "- Kinds: not a container (a script or library).\n"
              "- Ports: none.\n"
              "- Settings: DATA_DIR (./dev/data by default; the real path in .env).\n"
              "- Secrets (in .env; dummies in .env.dev): APP_SECRET_KEY, API_TOKEN.\n",
}


def _env_block(template, use_dev):
    """The KEY=value lines of a template's .env (real placeholders) or .env.dev (dev-dummy- values; a key
    whose dev value is None is a setting with a default in the code, so it is left out)."""
    lines = []
    for key, real, dev in _ENV_KEYS[template]:
        if use_dev and dev is None:
            continue
        lines.append(f"{key}={dev if use_dev else real}")
    return "\n".join(lines) + "\n"


def _files(template, name):
    """{relative path: (content, mode or None)} of the scaffold for `template`."""
    data_line = _AGENTS_DATA[template].format(name=name)
    files = {
        ".gitignore": (_GITIGNORE, None),
        ".env": (_ENV_REAL.format(body=_env_block(template, use_dev=False)), 0o600),
        ".env.dev": (_ENV_DEV.format(body=_env_block(template, use_dev=True)), None),
        "AGENTS.md": (_AGENTS.format(name=name, data_line=data_line,
                                     stack_lines=_AGENTS_STACK[template].format(name=name)), None),
        "dev/fixtures/sample.txt": ("one sample row per line; replace with a real captured sample\n", None),
    }
    if template == "pod":
        files.update({
            "compose.yaml": (_compose(name, live=True), None),
            "compose.dev.yaml": (_compose(name, live=False), None),
            "tests/test_compose_dev.py": (_COMPOSE_DEV_CHECK, None),
            "Containerfile": (_CONTAINERFILE, None),
            "app/__init__.py": ("", None),
            "app/main.py": (_APP_POD, None),
            "tests/test_app.py": (_TEST_POD, None),
            "README.md": (_README.format(
                name=name, template=template,
                dev_stack=f" brings up the dev stack (`compose.dev.yaml`, its own `{name}-dev` project),",
                deploy=f" Deploy the live stack with the real `.env`; data lands in the `{name}_data` and"
                       f" `{name}_state` volumes, which no session is granted.",
                data_doc=f"Live data in the `{name}_data` and `{name}_state` podman volumes (outside the repo "
                         "tree).",
                upstream_doc=" (and the upstream, if set)",
                facts=_README_FACTS[template],
                data_backup=f"Live data lives in the `{name}_data` and `{name}_state` volumes. agentbox does not "
                            "back them up; snapshot the volumes yourself."), None),
        })
    elif template == "job":
        files.update({
            "compose.yaml": (_COMPOSE_JOB.format(name=name), None),
            "compose.host.yaml": (_COMPOSE_JOB_HOST.format(name=name), None),
            "Containerfile": (_CONTAINERFILE_JOB, None),
            "app/__init__.py": ("", None),
            "app/main.py": (_APP_JOB, None),
            "tests/test_job.py": (_TEST_JOB, None),
            "dev/fixtures/in/sample.txt": ("one\ntwo\nthree\n", None),
            "README.md": (_README.format(
                name=name, template=template,
                dev_stack=" runs the job on `dev/fixtures/in/` (`podman-compose -f compose.yaml run --rm ...`, see"
                          " AGENTS.md),",
                deploy=" Schedule the job on the host (e.g. a systemd timer running `podman-compose -p"
                       f" {name} -f compose.yaml -f compose.host.yaml run --rm job`, after setting your folders in"
                       " compose.host.yaml); it is never deployed with `ab deploy`.",
                data_doc="Live inputs and outputs, in the host folders compose.host.yaml binds (outside the repo"
                         " tree).",
                upstream_doc=" (and the upstream, if set)",
                facts=_README_FACTS[template],
                data_backup="Live inputs and outputs live in the host folders compose.host.yaml binds. agentbox"
                            " does not back them up."), None),
        })
    else:
        files.update({
            "app/__init__.py": ("", None),
            "app/main.py": (_APP_PY, None),
            "tests/test_main.py": (_TEST_PY, None),
            "dev/data/.gitkeep": ("", None),
            "README.md": (_README.format(
                name=name, template=template, dev_stack="",
                deploy="", data_doc="The real data directory (`DATA_DIR` in the masked `.env`); in a session "
                                    "`DATA_DIR` is `./dev/data`.",
                upstream_doc=" (and the upstream, if set)",
                facts=_README_FACTS[template],
                data_backup="Live data lives at the real `DATA_DIR` (outside this repo); agentbox does not "
                            "back it up."), None),
        })
    return files


def _git(dest, *args, **kw):
    """Run git in `dest`, raising CalledProcessError on failure."""
    return subprocess.run(["git", "-C", dest, *args], check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, **kw)


def _git_identity(settings):
    """The scaffold commit's author: the same lookup sessions use, with a fallback so the commit is made."""
    name, email = git_user(settings)
    return name or "agentbox", email or "agentbox@localhost"


def _template_overrides(settings, template, name):
    """Doc files (only the OVERRIDABLE allowlist) a user may replace from
    `<config_dir>/templates/<template>/`, `{name}`-substituted. Returns {rel: (content, mode)}. Only the
    allowlisted filenames are ever read; a `.env`, `compose.yaml` or anything else in that dir is ignored, so
    the project's structure always comes from the built-in constants (PERSONALIZATION.md §3)."""
    out = {}
    d = os.path.join(settings.config_dir, "templates", template)
    for fn in OVERRIDABLE:
        p = os.path.join(d, fn)
        if os.path.isfile(p) and not os.path.islink(p):
            with open(p) as f:
                out[fn] = (f.read().replace("{name}", name), None)
    return out


def make(settings, a, *, out=print, warn=None):
    """Scaffold, commit and register a new project; returns the exit status. `a` is the parsed `ab project init`
    Namespace: `.template`/`.name`/`.upstream`, plus the project-setting override flags it shares with
    `ab project add`/`set` (`cli_project._add_project_setting_args`). Raises AgentboxError before writing
    anything for a bad flag or name; a tree it made is removed again if registration fails."""
    warn = warn or (lambda m: None)
    template, name, upstream = a.template, a.name, a.upstream
    if template not in TEMPLATES:
        raise AgentboxError(f"unknown template {template!r}; choose one of {', '.join(TEMPLATES)}")
    registry.check_name(name)
    if getattr(a, "reviews", None):
        # The flag comes with the settings shared with add/set, but a reviewer's root is a clone of its
        # builder, never a fresh scaffold.
        raise AgentboxError(f"--reviews does not apply to `ab project init`, which makes a new repository; "
                            f"make a reviewer with `ab project add {name} --reviews {a.reviews} --preset <p>`")
    reg = registry.load(settings.registry_path)
    if name in reg:
        raise AgentboxError(f"project {name} already exists; pick another name")

    repos_dir = os.path.realpath(os.path.expanduser(settings.repos_dir))
    dest = os.path.join(repos_dir, name)
    if os.path.exists(dest):
        raise AgentboxError(f"{dest} already exists; refusing to scaffold over it")

    # Every setting is checked BEFORE anything is written, so a bad flag leaves no tree behind for a
    # corrected retry to trip over. The template's default preset is resolved first, since the checks
    # (lockdown ceiling included) are relative to it.
    from . import cli, layout
    a.preset = a.preset or PRESET[template]
    cli.precheck_project_settings(settings, a)
    # The name may have state on disk from an earlier project (layout.py); refused here, before the tree
    # is written, with the same --reattach/--fresh answer `ab project add` takes.
    layout.check_registration(settings, name, dest, reattach=getattr(a, "reattach", False),
                              fresh=getattr(a, "fresh", False))

    files = _files(template, name)
    files.update(_template_overrides(settings, template, name))   # only OVERRIDABLE docs; structure stays built-in
    os.makedirs(dest, mode=0o700, exist_ok=True)
    try:
        for rel, (content, mode) in files.items():
            path = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write(content)
            if mode is not None:
                os.chmod(path, mode)
        os.makedirs(os.path.join(dest, "dev", "fixtures", "private"), exist_ok=True)

        who, email = _git_identity(settings)
        _git(dest, "init", "-q")
        _git(dest, "config", "user.name", who)
        _git(dest, "config", "user.email", email)
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "-m", f"ab project init {template}: {name} scaffold")
        if upstream:
            _git(dest, "remote", "add", "origin", upstream)
            try:
                _git(dest, "push", "-u", "origin", "HEAD")
            except subprocess.CalledProcessError as e:
                raise AgentboxError(f"pushed nothing: `git push` to {upstream} failed:\n{e.stdout}")
    except BaseException:
        # Leave no half-made tree behind if anything above fails.
        import shutil
        shutil.rmtree(dest, ignore_errors=True)
        raise

    # Register and grant-check the project the moment it exists. `a` already carries the project-setting
    # override flags (ab project init shares their definition with ab project add/set) and its preset; only `root`
    # is init-specific, filled in here.
    a.root = dest
    try:
        cli.cmd_project_add(settings, a)
    except BaseException:
        # A refusal at registration (grantcheck, overlap, ...) would leave a fresh tree that makes the corrected
        # retry fail with "already exists". Removed only if the project did not get registered: once it is in
        # the registry, its root is the project's and stays.
        if name not in registry.load(settings.registry_path):
            import shutil
            shutil.rmtree(dest, ignore_errors=True)
            warn(f"ab: removed the scaffold {dest}, since {name} was not registered")
        raise

    out(f"\nscaffolded {template} project {name} at {dest}")
    out(f"  start:  ab session start <agent> {name}")
    if template == "pod":
        out(f"  data:   live data is the podman volume {name}_data (outside the repo); sessions never see it")
    out(f"  secrets: real values go in {dest}/.env (gitignored, masked); the agent sees .env.dev as .env")
    if upstream:
        out(f"  upstream: pushed to {upstream} — this backs up CODE only, NOT .env"
            + (f" or the {name}_data volume" if template == "pod" else ""))
    else:
        out("  upstream: none set (pass --upstream <url> to add an off-box CODE backup)")
    out("  note: the upstream and `git` back up code only. .env is gitignored; "
        + (f"the {name}_data volume is yours to snapshot." if template == "pod"
           else "there is no live-data volume in this template."))
    return 0
