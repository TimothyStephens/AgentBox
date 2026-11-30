# Runtime: where the session binaries come from

`PERSONALIZATION.md` covers an agent's config, state and plugins. This covers the **executables** `ab session start`
puts in a session — the agent CLI and the tools around it: which image they live in, how they are pinned, and
how to upgrade them. All of it is read from `images/*/Containerfile`, the `Makefile`, and the adapters; no
executable is host-mounted (only config/state are — see `PERSONALIZATION.md`).

## The image chain

`node:26-bookworm-slim` → **`agentbox-base`** → **`agentbox-{claude,omp,pi}`** → optionally **your own layer**.
`ab session start` uses the agent image's `:latest` tag, or your layer when one is built for that exact image
(`ab image build <agent>`; see `PERSONALIZATION.md`).

| Image | Built by | On |
|---|---|---|
| `localhost/agentbox-base:latest` | `make base-image` → `images/base/Containerfile` | `docker.io/library/node:26-bookworm-slim`, digest-pinnable with `OS_BASE_DIGEST` |
| `localhost/agentbox-claude:latest` | `make claude-image` → `images/claude/Containerfile` | `agentbox-base` |
| `localhost/agentbox-omp:latest` | `make omp-image` → `images/omp/Containerfile` | `agentbox-base` |
| `localhost/agentbox-pi:latest` | `make pi-image` → `images/pi/Containerfile` | `agentbox-base` |
| `localhost/agentbox-<agent>-user:<key>` | `ab image build <agent>` → `<profile>/Containerfile` | the agent image above |

`agentbox-base` comes in two variants from one Containerfile: stage `core` always, and stage `playwright`
(core plus Python Playwright and its headless Chromium) when `image_playwright = true` in `agentbox.toml` or
`make base-image PLAYWRIGHT=1`. Both are tagged `agentbox-base`; the `agentbox.playwright` label (a version, or
`none`) says which, and every image built on it inherits the label.

Each `make …-image` also tags `:<date>` for history. The agent builds are `--pull=never`, so they layer on
the **local** base and never fetch one; they fail loudly if `agentbox-base` is missing and warn when it is
older than `BASE_WARN_DAYS` (default 14).

Until 4 Nov 2026 the agent images were `FROM localhost/{claudecode,omp-env}` — bases built outside this
repo — so a session ran whatever CLI those happened to hold (56 and 59 days old when it was last checked,
and in OMP's case a version its own Containerfile had not asked for). They install the CLI themselves now.
Node lives in the base rather than in each layer: every agent needs it (Claude Code declares
`engines.node >= 22`, OMP installs with npm, Pi runs on it), and taking it from the official node image means there is no
node checksum of ours to keep current.

## Where each executable lives

| Executable | In-session path | Origin | Pinned where |
|---|---|---|---|
| `claude` (Claude Code CLI) | npm global prefix, on PATH | `npm install -g` in `images/claude/Containerfile` | `CLAUDE_VERSION` in the `Makefile` — **2.1.318** |
| `omp` (OMP CLI) | npm global prefix, on PATH | `npm install -g --ignore-scripts @oh-my-pi/pi-coding-agent` in `images/omp/Containerfile` | `OMP_VERSION` in the `Makefile` — **18.13.3** |
| `pi` (Pi coding agent CLI) | npm global prefix, on PATH | `npm install -g --ignore-scripts @earendil-works/pi-coding-agent` in `images/pi/Containerfile` | `PI_VERSION` in the `Makefile` — **1.5.2** (runs on the base's node alone: no Bun, no Chromium) |
| `bun` (OMP's extension runtime) | `/root/.bun/bin/bun`, first on PATH | `ADD --checksum` from the GitHub release, unzipped | `BUN_VERSION` + `BUN_SHA256` in the `Makefile` — **1.4.4** (OMP 18.13.3 declares `engines.bun >= 1.4.4`) |
| `node`, `npm` | base image PATH | `node:26-bookworm-slim` | the OS base's digest (`OS_BASE_DIGEST`) |
| `podman` (podman-remote, static) | `/usr/local/bin/podman`, ahead of `/usr/bin` on PATH (so it shadows a Debian podman; Bun's directory is prepended in front of both in the OMP image) | `ADD --checksum` from GitHub in `images/base/Containerfile` | `PODMAN_REMOTE_VERSION` + `PODMAN_REMOTE_SHA256` — **5.7.0** (matches the host podman service major) |
| the compose tool | base image site-packages | `pip --require-hashes` in the base | `images/base/requirements.txt` — **1.5.0** (with `python-dotenv` 1.2.3, `pyyaml` 6.0.3) |
| `debugpy` (OMP only) | image site-packages | `pip --require-hashes` | `images/omp/requirements.txt` — **1.8.22** |
| `git`, `curl`, `jq`, `rsync`, `rg`, `fd`, `gcc`/`g++`/`make`, `python3`+venv, `python` (python-is-python3, since 19 Nov) | base PATH | `apt-get install` in the base | distro version (apt verifies its own packages) |
| Python Playwright + `playwright` CLI (**opt-in**, every agent image) | base site-packages, `/usr/local/bin/playwright` | `pip --require-hashes` in the base's `playwright` stage | `PLAYWRIGHT_VERSION` in the `Makefile` and `images/base/requirements-playwright.txt` — **1.65.2** (with `greenlet` 3.5.6) |
| Playwright's `chromium-headless-shell` (**opt-in**) + its libraries and fonts | `/opt/ms-playwright/chromium_headless_shell-1255/` (`PLAYWRIGHT_BROWSERS_PATH`), read-only | `ADD --checksum` of the zip `playwright install` would fetch; libraries by `playwright install-deps` (apt) | `PLAYWRIGHT_CHROMIUM_REVISION`/`_VERSION` + `PLAYWRIGHT_SHELL_SHA256` — **1255 / 159.0.8154.6** (the build asserts the package's `browsers.json` agrees) |
| `chromium` + its runtime libraries (OMP only) | `/usr/bin/chromium` | `apt-get install` in the OMP layer | distro version |

Nothing is host-mounted at runtime. The podman client talks over the gate's Unix socket to the **host's**
podman service — see `docs/design.md`, "Podman access".

## How a pin is enforced

A pin that is only written down is not a pin. omp-env declared `ARG OMP_VERSION=18.1.3` *above* its `FROM`,
so the ARG was out of scope where it was used: the build asked for 18.1.3, installed npm's latest, and said
nothing. So:

- every download is verified **before use** — `ADD --checksum` (podman checks it), `pip --require-hashes`,
  apt's own signatures, and npm's integrity metadata for an exact version;
- each agent build then **runs the installed binary and greps its output for the pinned version**, so the
  Containerfile cannot claim a version the image does not have;
- that version goes on the **`agentbox.cli-version`** label, and `make` re-checks the built image against
  its own label;
- `ab project selftest` reports the label per session (`PASS  claude CLI version: 2.1.318`), and `ab image build`
  compares a personal layer against both the label and the harness image's own answer.

`tests/unit/test_images.py` holds the Containerfiles to this by reading them: no unchecksummed `ADD`, no
`curl | sh` in a `RUN`, no pip without `--require-hashes`, every ARG in scope where it is used, and every
ARG without a default actually passed by the `Makefile`.

To see what a built image carries:

```bash
podman run --rm --entrypoint "" localhost/agentbox-claude:latest claude --version
podman run --rm --entrypoint "" localhost/agentbox-omp:latest    omp   --version
podman run --rm --entrypoint "" localhost/agentbox-pi:latest     pi    --version
podman image inspect localhost/agentbox-base:latest --format '{{index .Config.Labels "agentbox.base"}}'
podman image inspect localhost/agentbox-claude:latest --format '{{index .Config.Labels "agentbox.playwright"}}'
```

## Upgrading

### An agent CLI (`claude` / `omp` / `pi`)

Edit `CLAUDE_VERSION`, `OMP_VERSION` or `PI_VERSION` in the `Makefile` and rebuild that image. The build fails if the
installed binary does not report the new pin, so a typo is caught at build time rather than in a session.

```bash
make claude-image        # or: make omp-image, make pi-image
make claude-live         # or: make omp-live, make pi-live (the agent against its real model)
```

`:latest` is retagged, and `ab session start` picks it up on the next session. The image ID changes, so a personal
layer built on the old one goes stale: `ab session start` says `personal layer out of date` and runs the plain harness
image until `ab image build <agent>` is run again. Images agentbox built earlier are removed by
`ab session gc` after `image_keep_days`, keeping the newest per tag.

### The OS base, Bun, or the OS packages

```bash
podman pull docker.io/library/node:26-bookworm-slim
podman image inspect docker.io/library/node:26-bookworm-slim --format '{{index .RepoDigests 0}}'
make base-image OS_BASE_DIGEST=sha256:<that>   # then rebuild every agent image
make claude-image omp-image pi-image
```

Bun's version and checksum are `BUN_VERSION`/`BUN_SHA256` in the `Makefile`; the checksum comes from the
release's own `SHASUMS256.txt`.

### Playwright (opt-in)

```bash
# in the Makefile:
#   PLAYWRIGHT_VERSION := <new version>            (and the same in images/base/requirements-playwright.txt,
#                                                   with its --hash lines and greenlet's)
#   PLAYWRIGHT_CHROMIUM_REVISION / _VERSION := what that version's driver/package/browsers.json names for
#                                              chromium-headless-shell
#   PLAYWRIGHT_SHELL_SHA256 := $(curl -sSfL <the PLAYWRIGHT_URL the Makefile prints> | sha256sum)
make base-image          # with image_playwright = true, or PLAYWRIGHT=1
make claude-image omp-image pi-image
```

The build fails on any of the three disagreeing: the package version, `browsers.json` against the browser
pins, and the zip against its checksum. Playwright itself verifies no checksum on its downloads, which is why
the browser is not fetched with `playwright install`; there is no published checksum either, so the first one
is taken on the host and later builds are held to it.

### The podman client (shared by every image)

```bash
# in the Makefile:
#   PODMAN_REMOTE_VERSION := <new version>
#   PODMAN_REMOTE_SHA256  := <that release's shasums entry for podman-remote-static-linux_amd64.tar.gz>
make base-image          # it lives in the base now, so one rebuild serves every agent
make claude-image omp-image pi-image
```

The `ADD --checksum` step fails the build if the download does not match the SHA256, so the version and
checksum must be changed together. Keep it on the host podman service's major version.

### The compose tool / debugpy

Edit the version **and its `--hash` line** — the shared entries in `images/base/requirements.txt`, OMP's
`debugpy` in `images/omp/requirements.txt` (`pip install --require-hashes` refuses a mismatch) — then
rebuild the image that holds it (`make base-image` for the shared ones, then every agent image: `make claude-image
omp-image pi-image`).
