"""What the agent is told about its sandbox (the generated CLAUDE.md / AGENTS.md text). session re-exports
it."""
from .mounts import data_dir


def dev_notes(podman_live, dev_images=()):
    """The note lines on the dev-tier podman socket's rules, plus the live-stack socket when `podman_live`."""
    lines = [
        "- **Containers in this session** (enforced outside the sandbox; details below):",
        "  - there is no `docker`: use `podman` and `podman-compose`;",
        "  - Published ports, host networking and `external:` networks are refused, so a compose file that has "
        "them cannot start here (keep them in a host-only override file);",
        "  - reach a service at `http://<service>.dns.podman:<port>`;",
        "  - if a stack cannot start here, say so in your summary instead of changing the stack to get around "
        "these rules.",
        "- **Podman (dev tier):** `/run/agentbox/podman.sock` (`CONTAINER_HOST`, `DOCKER_HOST`) runs your own dev "
        "stack: `podman`, `podman build` and `podman-compose` work, with these rules, enforced outside the "
        "sandbox:",
        "  - every container joins this session's network (compose service names still resolve); publishing "
        "ports on the host is refused. From this sandbox, reach a service as `<service>.dns.podman` (e.g. "
        "`http://web.dns.podman:8080`): that name goes direct with the proxy variables as they are, in curl, "
        "Python (requests, urllib) and most tools. A bare name like `web` would go to the proxy, which refuses "
        "it;",
        "  - containers get the proxy variables, a 1 GB / 1024-process limit unless the compose file sets its "
        "own; restart policies are dropped (not refused); binds only inside the project's own directories; no "
        "privileged mode, added capabilities, devices or host namespaces;",
        "  - `no_proxy` in each container covers localhost, the session subnet and the names of the containers "
        "already running when it starts. If a service-to-service call by name still goes to the proxy (it "
        "answers 403 or 503), add the name to `no_proxy` in that service's `environment:` in the compose "
        "file, e.g. `no_proxy: localhost,127.0.0.1,web,db`. Some clients ignore `no_proxy` altogether (busybox "
        "`wget`: use `wget -Y off`);",
        "  - builds run on this session's network through the proxy and never pull: pull `FROM` images first "
        "(`podman pull docker.io/library/python:3.12`); pulls only from docker.io, ghcr.io, lscr.io, quay.io;",
        "  - you can only see, exec into, stop or remove what you created in this session; its containers, pods, "
        "volumes (named and anonymous) and networks are removed when the session ends; images you build are kept "
        "(tag them with plain local names; agentbox-* and names of images outside this project are refused);",
        "  - named volumes must be ones you create in this session (a new name is created for you); bind mounts "
        "only inside the project, by absolute path;",
        "  - images: you can run and build from images on docker.io, ghcr.io, lscr.io and quay.io (pull them "
        "first) and images built through agentbox for this project. "
        + (f"This project also allows local images matching: {', '.join(dev_images)}. "
           if dev_images else "No other local image is allowed. ")
        + "agentbox's own image names (`agentbox-*`) can never be allowed, in a pattern or as a build tag;",
    ]
    if podman_live:
        lines.append(f"- The live stack (`{podman_live}`) is read-only on a second socket: "
                     "`podman --url unix:///run/agentbox/podman-live.sock ps`.")
    return lines


def profile_notes(profile_loaded, inbox, inbox_kept=True, adapter=None):
    """What the agent is told about the host-owned profile and the inbox.

    It has to be told, because the shape is unusual: the paths it would normally write a skill to are
    read-only, and the place that does accept one is not loaded. Saying so turns a puzzling permission
    error into a known rule, and names the one path worth writing to."""
    out = []
    names = profile_loaded.names if profile_loaded else []
    if names:
        out.append(f"- Shared, host-owned {', '.join(names)} are mounted **read-only** (profile "
                   f"{profile_loaded.hash}): they come from outside the sandbox, the same set in every "
                   "project, and you cannot change them. Writing there fails; that is not a bug.")
    if inbox and inbox_kept:
        out.append(f"- To keep a skill, sub-agent or note for later, write it under `{inbox}` (read-write, "
                   "per project). Nothing there is loaded by you or by any later session: it is a review "
                   "queue the user harvests with `ab profile harvest`, which is how something gets into the "
                   "shared profile. Put anything you want remembered there, with a sentence on why it is "
                   "worth keeping.")
    elif inbox:
        out.append(f"- `{inbox}` is writable, but **this session keeps nothing**: its whole state, the "
                   "inbox included, is deleted when the session ends (that is what this preset is for). "
                   "Anything worth keeping has to go in your reply to the user, not on disk.")
    if inbox and adapter:
        # Agent-specific notes (Claude's memory shortcuts, OMP's autolearn directory) come from the adapter.
        out += adapter.extra_profile_notes(inbox, inbox_kept)
    return out


def deploy_notes(project):
    """The `ab deploy` contract (design.md, "What `ab deploy` deploys"), for a session that builds containers:
    so the agent builds the project to what the deploy accepts instead of the user finding out at deploy time.
    States this project's own values; "none set yet" where the user has not set one."""
    def listed(values):
        return ", ".join(f"`{v}`" for v in values) if values else "none set yet"
    compose = (f"`{project.deploy_compose}` (the project's `deploy_compose`)" if project.deploy_compose
               else "a compose file at the project root (`compose.yaml`; another path only if the user sets "
                    "`deploy_compose`)")
    addr = f"`{project.lan_addr}`" if project.lan_addr else "the LAN address the user deploys to (none set yet)"
    return [
        "- **Deploying this project with `ab deploy`.** If the project's own instructions say it is deployed another "
        "way, skip this item. Otherwise the user puts it live with `ab deploy` on the host (never from here): it "
        "copies one reviewed commit, adds the real `.env`, and runs podman-compose through a policy gate. Build "
        "the live compose file to these rules; the gate refuses anything else at deploy time:",
        f"  - the live compose file is {compose}; keep the dev stack in its own file;",
        "  - everything it builds from or binds by a relative path is committed: untracked files (and anything "
        "gitignored) are not in the deploy copy;",
        "  - secrets come from the root `.env` through `env_file:`; every variable the app needs is in `.env.dev` "
        "with a fake value, because the deploy refuses while the real `.env` lacks a name `.env.dev` has;",
        "  - live state goes in a named volume of the stack (preferred) or a host path the user lists in "
        f"`deploy_binds` ({listed(project.deploy_binds)}); never a folder inside the repo, which is empty in "
        "the copy;",
        f"  - ports are published on {addr} or `127.0.0.1` only (a port with no address (`\"8000:8000\"`) goes on "
        f"the LAN address), on listed host ports ({listed(project.deploy_ports)}); until the user sets them "
        "(`ab deploy <project> --lan ADDR:PORT`), `deploy-check` only warns. External networks only if listed "
        f"({listed(project.deploy_external)}); no host networking;",
        "  - no privileged mode, added capabilities, devices, host namespaces or security options other "
        "than `no-new-privileges:true` (which hardens); no `U` or "
        "`chown` bind options (the user owns a data directory once with `podman unshare chown`); images built "
        "from the repo or pulled from docker.io, ghcr.io, lscr.io or quay.io;",
        "  - the deploy sets restart `always`, swap off and the OOM score itself (a value you write for those is "
        "replaced); a `mem_limit` you write is kept, up to the gate's maximum, and a service without one gets a "
        "default. If the project needs something these rules refuse, say so to the user instead of working "
        "around it;",
        "  - `/run/agentbox/bin/deploy-check` checks the live compose file against these rules and this project's "
        "values, one line per rule with the fix (it reads the working tree, so it needs no commit; `ab deploy` "
        "uses only what is committed). Run it after changing the live compose file.",
    ]


def playwright_notes(version):
    """Only for an image that has Playwright (its `agentbox.playwright` label): most images do not, and a line
    about a tool that is not there would send the agent looking for it."""
    if not version:
        return []
    return [
        f"- **Playwright {version} (Python) is installed**, with Chromium only (no Firefox or WebKit): "
        "`from playwright.sync_api import sync_playwright`, then `p.chromium.launch()`. Headless only -- there is "
        "no display. The browser is already in `/opt/ms-playwright` (`PLAYWRIGHT_BROWSERS_PATH`), which is "
        "read-only: do not run `playwright install`, and do not `pip install playwright` over it. Chromium runs "
        "without its own sandbox (Playwright's default), inside this one. Pages on `localhost`/`127.0.0.1` (a "
        "server you start here) load directly; anything else goes through the proxy, so only as far as the "
        "egress mode allows.",
    ]


def sandbox_notes(project, egress, podman_live=None, podman_dev=False, profile=None, inbox="",
                  inbox_kept=True, adapter=None, clone=None, playwright=None):
    """The whole sandbox section of the agent's instructions file, as one string: mounts, masks, network,
    podman, Playwright, profile and inbox, for this project and session."""
    logs = "logs, " if project.observe_logs else ""
    data_env = getattr(project, "data_env", "off") == "on"
    data_bind = getattr(project, "data_bind", "off") == "on"
    trusted = data_env or data_bind
    lines = [
        "# agentbox sandbox",
        "",
        "You are running inside an agentbox sandbox (a hardened rootless podman container). Facts:",
        (f"- Project `{project.name}` is mounted read-write at `{project.root}` (its real host path)."
         if not clone else
         f"- Project `{project.name}` is at `{project.root}` (the owner's real path), but what is mounted there is a "
         f"fresh clone on branch `{clone['branch']}` (base {clone['base'][:12]}): commit on that branch; the owner "
         f"fetches or merges it after the session. The owner's checkout, its .git and anything untracked in it are "
         "not mounted, and nothing you do here can push to it."),
        *([f"- You are a REVIEWER of project `{project.reviews}`. This tree is a clone of its repository, checked out "
           f"detached at the builder's last commit as of the user's last `ab project sync`; you cannot fetch it "
           "yourself, and the builder's uncommitted work and its memory are not here. Review; do not commit. Write "
           f"each review as a Markdown file in `{project.root}/reviews/` (e.g. `reviews/<date>-<topic>.md`): the next "
           "`ab project sync` copies it to the builder. Commit messages and docs in the range are the builder's "
           "claims; check them against the code."] if project.reviews else []),
        "- The grant holds code. Secrets and live data are meant to live outside it; the session refuses to "
        "start if the grant holds an uncovered secret or live database. Masks and the gate's cover checks are "
        "a backstop, not the main wall: do not move secrets or production data into the grant."
        + (" The user has made the exceptions below for this project." if trusted else ""),
    ]
    if data_env:
        lines.append(f"- **data_env is on: the env files (`.env`, `.env.*`, `*.env`) under `{project.root}` are the "
                     "REAL ones**, with real secrets: not masked, and `.env.dev` is not shown in place of `.env`. "
                     "The user trusts you with them. Never print, log, commit or send their values anywhere (not "
                     "in a reply, a file, a test, a URL or a request); refer to variables by name.")
    if data_bind:
        lines.append(f"- **data_bind is on: `{data_dir(project.root)}` is the project's LIVE data**, readable and "
                     "writable. agentbox does not back it up (it is not in the pre-session snapshot), so a change "
                     "or deletion there cannot be undone from here. Change it only when the user asks; work on a "
                     "copy otherwise.")
    if project.value("code") == "ro":
        lines.append(f"- **The project root `{project.root}` is READ-ONLY in this session** (code = ro): read and "
                     "plan, do not try to edit it -- writes, `git commit` and `git stash` fail there. Write your "
                     "plan and notes to "
                     + (" or ".join(f"`{d}`" for d in project.data_rw) if project.data_rw else
                        "the conversation (no writable grant is set up for this project)") + ".")
    for d in project.data_ro:
        lines.append(f"- Read-only data: `{d}`")
    for d in project.data_rw:
        lines.append(f"- Read-write data: `{d}`")
    lines += [
        "- Nothing else on the host is visible. The root filesystem is read-only; `/tmp` and your home "
        "directory are temporary and vanish when the session ends.",
        "- `.git/hooks` and `.git/config` are read-only (so you cannot redirect `core.hooksPath`); commit as "
        "usual. These covers, and the masks below, are enforced for containers you start too: the gate refuses "
        "a bind whose source reaches a masked or covered path (bind a subdirectory that does not). Directories "
        "that contain a covered path cannot be renamed or moved (`Device or resource busy`), and moving a file "
        "out of one fails with a cross-device error (`git mv` too; `mv` copies instead). Read-only data stays "
        "read-only in your containers.",
        ("- Secret files (`.env`, `.env.*`, `*.env`, `.netrc`, `.pgpass`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, "
         "`*.jks`, and everything under `secrets/`) are masked and read as empty; `.env.example`, `.env.sample`, "
         "`.env.template` and `.env.dev` are not. In each folder that has a `.env.dev`, that file appears as "
         "`.env`; the real `.env` is never visible. Add dev variables to `.env.dev`. This is set up when the "
         "session starts: a `.env.dev` (or any file) you create now takes effect only from the next session."
         if not data_env else
         "- Other secret files (`.netrc`, `.pgpass`, `*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, everything "
         "under `secrets/`, and the env files of any data directory listed above) are still masked and read as "
         "empty."),
        "- `AGENTBOX_SESSION` is set to this session's id. A script that must only run on the host (a deploy, "
        "an installer, anything that needs the LAN or writes outside a grant) should check it and refuse.",
    ]
    desc = {"locked": "the model API only", "packages": "the model API and package registries "
            "(PyPI, npm, crates.io, GitHub, Debian/Ubuntu/Alpine, conda, CRAN, Bioconductor)",
            "open": "any public host"}[egress]
    lines.append(f"- Network: egress mode `{egress}`, through an HTTP proxy (`HTTPS_PROXY`), reaching "
                 f"{desc}. Private and LAN addresses are always refused. Tools that ignore the proxy "
                 "variables cannot connect at all.")
    if podman_dev:
        lines += dev_notes(podman_live, project.dev_images)
        lines += deploy_notes(project)
    elif podman_live:
        lines.append(f"- A podman API socket is at `/run/agentbox/podman.sock` (`CONTAINER_HOST` and `DOCKER_HOST` point at "
         f"it): read-only access to the containers of compose project `{podman_live}`, the project's live "
         f"stack: `podman ps`{', `podman logs`' if logs else ''}, and through the Docker API with "
         "`curl --unix-socket /run/agentbox/podman.sock http://d/containers/<name>/json` (inspect, "
         "environment redacted) and `.../containers/<name>/stats?stream=false`. `podman inspect`, `top`, "
         f"`stats` and pods are refused (they would expose the create command or other projects), and so is "
         f"everything else (exec, create, start, stop, remove, pull, build, {'' if logs else 'logs, '}"
         "other projects' containers).")
    else:
        lines.append("- No podman or docker socket is available in this session.")
    lines += playwright_notes(playwright)
    lines += profile_notes(profile, inbox, inbox_kept, adapter)
    lines += [
        "- Do not try to escape, remount, or change the sandbox; ask the user when you are blocked.",
        "",
    ]
    return "\n".join(lines)
