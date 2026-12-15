# Decisions

Deviations from, and refinements of, `docs/design.md`. Newest last. The design doc is updated to match each entry.

## 2026-09-29 · Claude Code authenticates with a setup-token token, not an API key

- **What:** Claude Code gets `CLAUDE_CODE_OAUTH_TOKEN` from a dedicated token made with `claude setup-token`, kept in `~/.config/agentbox/claude-oauth-token` (regular file, owned by the user, mode `0600`; the launcher refuses anything else). The key gateway is deferred. `ab keys rotate claude` tells you to run `claude setup-token` and replaces the file.
- **How it enters the session:** the file is bind-mounted read-only at `/run/agentbox/claude-token`, and a one-line wrapper exports it just before `exec claude`. It is never on a command line and never in the container's podman config, so `podman inspect` and podman's storage do not hold it.
- **Accepted risk:** the agent can read its own token in every egress mode. It is a dedicated token that can only make model requests, and it can be revoked without logging out the host.
- **Conditions:** the token never lands in a session directory, a log, a backup or selftest output (integration tests grep for a fake token in all of them). No header-swapping proxy is built for the subscription token.
- **Why:** there is no paid API key; spike 4 showed the gateway plumbing works but has nothing to hold.

## 2026-09-29 · Claude state is per project, seeded by copy

- **What:** each project has a persistent, writable `CLAUDE_CONFIG_DIR` at `~/.local/share/agentbox/<project>/claude/`, so history and `--resume` survive between sessions. At session start the launcher copies `settings.json`, `CLAUDE.md` and `commands/` from `~/.config/agentbox/claude/` into it, overwriting only those files. The host's `~/.claude` is never mounted: on this VM it is the builder's config, hooks included.
- **Why:** a read-only mount makes Claude Code fail on writes; the design's `~/.local/share/agentbox/<agent>/` layout is replaced by `<project>/<agent>/` so all of a project's state sits in one place.

## 2026-09-29 · The agent runs as the host user, with a tmpfs home

- **What:** `--userns=keep-id`, so the agent is `vmuser` inside the container and written files stay owned by `vmuser`. `HOME` is the host home path, as a tmpfs owned by the user; project mounts sit under it at their real paths.
- **Why:** the Claude image runs as root with a root-owned `HOME=/config`, and Claude Code refuses `--dangerously-skip-permissions` as root.

## 2026-09-29 · Egress defaults to `packages`; `open` only when the project says so

- **What:** for every agent, egress is `packages` unless the project's own config says `egress = "open"`. The `pods` preset now defaults to `packages` (was `open`). A preset, including a custom one, cannot grant `open` by itself. `lockdown` stays `locked` and remains a ceiling.
- **Why:** the widest egress should be a per-project choice written down next to the project, not a side effect of choosing a preset.

## 2026-09-29 · Squid rules tightened

- **What:**
  - CONNECT only to port 443; plain HTTP only to ports 80 and 443 (except the local model rule).
  - The private list adds `0.0.0.0/8` (on Linux that is the proxy itself), `192.0.0.0/24`, `198.18.0.0/15`, multicast and reserved ranges, `::/128`, `ff00::/8`, and the VM's own addresses read at session start.
  - `locked` allows the adapter's model domains only (Claude: `api.anthropic.com`), plus `192.0.2.2:8080`.
  - `packages` adds: `pypi.org`, `.pythonhosted.org`, `registry.npmjs.org`, `.crates.io`, `crates.io`, `.github.com`, `github.com`, `.githubusercontent.com`, `.debian.org`, `.ubuntu.com`, `dl-cdn.alpinelinux.org`, `conda.anaconda.org`, `repo.anaconda.com`, `cloud.r-project.org`, `.bioconductor.org`, `bioconductor.org`. Container registries are not on it: pulls happen on the host (next entry).
  - Anything else is a per-project `extra_domains` addition.
- **Why:** the design's `open` rule (`allow all`) allowed CONNECT to any port, and its private list missed ranges that reach the proxy or the host.

## 2026-09-29 · Image pulls are controlled in the gate (step 5)

- **What:** the gate allowlists registries for `images/pull` and for pulls triggered by container create: `docker.io` (`registry-1.docker.io`, `auth.docker.io`, `production.cloudflare.docker.com`), `ghcr.io` (`pkg-containers.githubusercontent.com`), `lscr.io`, `quay.io` (`.quay.io`). Builds are forced to never pull, so `FROM` images must already exist. Selftest adds: a pull from an unlisted registry is refused; a build with an unpulled `FROM` fails without touching the network.
- **Why:** pulls run on the host, outside squid, and an image name can carry data to any server.

## 2026-09-29 · Secret masking scope

- **What:** masks apply in every subdirectory of every grant: files named `.env`, `.env.*`, `*.pem`, `*.key` get `/dev/null`, directories named `secrets` get an empty tmpfs. Exempt: `.env.example`, `.env.sample`, `.env.template`, `.env.dev`. The walk skips `.git`, `node_modules`, `.venv`, `venv`, `__pycache__` and a per-project `mask_skip` list. Symlinks are not followed. Masks are computed at session start: a secret file created during the session is not masked.
- **Dev swap:** where a directory holds `.env.dev`, it is mounted read-write at `.env`. If there is no `.env` yet, the launcher creates an empty one (mode 0600) as the mount point.
- **Why:** `.env.example` is meant to be committed and read; some data folders hold millions of files.

## 2026-09-29 · Backups

- **What:** read-write grants are rsynced before each session to `~/.local/share/agentbox/backups/<project>/<timestamp>-<session>/`, with `--link-dest` to the previous snapshot. `.git` is kept (a restore without objects is useless for undoing git damage). Excluded: `.venv`, `venv`, `node_modules`, `__pycache__`, common build caches and the project's `mask_skip` list. Retention: the last 5 snapshots plus the newest of each day for 7 days. A warning is printed when a snapshot's size passes `backup_warn_mb`. No session can mount the backups directory.

## 2026-09-29 · Resource limits and one slice for all agentbox containers

- **Measured (29 Sep):** the host's RAM, cores and swap; the `cpu`, `memory` and `pids` controllers are delegated to vmuser; the other live stacks and a local model runtime (with a model loaded) used the rest.
- **Agent container:** `--memory=4g --memory-swap=4g --cpus=3 --pids-limit=4096 --oom-score-adj=500` (900 until 30 Sep; see "The OOM score margin" below). Rootless podman can raise the OOM score, so under host memory pressure the kernel kills agent containers before live services.
- **Containers the agent creates** (gate, step 5): `--memory=1g --pids-limit=1024 --oom-score-adj=1000` unless the compose file sets its own.
- **One cap for everything:** every container `ab` starts, and every container the gate creates, runs with `--cgroup-parent=agentbox.slice`; the gate refuses a client-supplied cgroup parent. `deploy/agentbox.slice` sets `MemoryMax` (RAM − the other live stacks − the model runtime's share − 1 GB headroom, capped at 6G), `MemorySwapMax=0` and `TasksMax`. Tim installs it with `make install-slice`. The launcher refuses to start while the slice is not loaded (unless `cgroup_parent` is set to empty), and warns when the slice is above 75% of its memory cap. If rootless `--cgroup-parent` with a user slice does not work on this host, the fallback is a gate budget counted across all sessions.

## 2026-09-29 · Resource names and labels are configurable

- **What:** everything a session creates is named `<prefix><agent>-<project>-<n>[-role]` and carries `agentbox.session`, `agentbox.project`, `agentbox.owner=<project>/<session>`, `agentbox.role`, plus the configured extra labels. Defaults: prefix `ab-`, label `agentbox=1`. The test suites use prefix `abt-<run>-` and labels `agentbox-test=1`, `agentbox-test-run=<run>`.
- **Why:** the design's `<agent>-<project>-<n>` cannot meet the build's `abt-` rule, and cleanup must be able to select exactly one test run.

## 2026-09-29 · Dummy fixture uses busybox httpd

- **What:** `tests/fixtures/dummy/` uses `busybox:1.36` httpd instead of nginx. **Why:** already on the host, and proven in the spikes.

## 2026-09-29 · Every tmpfs is mounted with `notmpcopyup`

- **What:** podman's tmpfs mounts copy whatever is at the mount point into the new tmpfs by default (`tmpcopyup`). A tmpfs over a `secrets/` directory therefore held a copy of the secrets. Every tmpfs the launcher creates (`/tmp`, `HOME`, masked directories) now carries `notmpcopyup`, and the argv audit refuses any tmpfs without it. Masked directories are also chowned to the agent (`U=true`) so they are usable, empty and writable. The selftest checks that a masked directory is empty.
- **Why:** found by the step 1 integration test; an earlier pass was an accident (the copied directory was unreadable to the agent, not empty).

## 2026-09-29 · Commits from the sandbox use the host's git identity

- **What:** the sandbox has no git config of its own, so only `user.name` and `user.email` are passed, as `GIT_AUTHOR_*` and `GIT_COMMITTER_*` environment variables, from the host's global git config or from `git_name`/`git_email` in `agentbox.toml`. `~/.gitconfig` is never mounted; no other host git config (hooks, credential helpers) enters the sandbox.
- **Committer marked:** the committer name is `<name> via agentbox-<agent>`, so agent commits are identifiable in `git log --format='%cn'`.

## 2026-09-29 · OOM order inside the slice: dev stack first, then the agent

- **What:** the agent container (and its proxy) run with `--oom-score-adj=500` (was 900, changed 30 Sep; see "The OOM score margin" below); containers the gate creates get 1000. The slice stays at `MemoryMax=4400M` and the agent's own cap at 4g. Rootless podman accepts these here: the user's default is 0 and raising it is allowed.
- **Worst case, accepted:** the nightly model run plus a full slice reaches all of RAM. The cap was kept deliberately, relying on the OOM scores; the slice file's comment says so.

## 2026-09-29 · Builds get a cgroup parent under the slice (gate, step 5)

- **What:** the build API takes `cgroupparent`, but the podman service treats it as a cgroupfs path, not a systemd unit. Tested on this host with a remote build whose `RUN` step read its own cgroup:
  - `agentbox.slice`: fails, `Permission denied` creating `/sys/fs/cgroup/agentbox.slice`.
  - The slice's full path while the slice is idle: the runtime creates the directory itself, and the step runs with `memory.max = max`, uncapped.
  - The slice's full path while the slice is active: fails (cgroup v2 allows no processes in an inner node).
  - A child of the active slice (`/user.slice/user-<uid>.slice/user@<uid>.service/agentbox.slice/<session>-build`): works. The step lands there, and the slice's cap applies to it as an ancestor.
- **So:** the gate sets that child path only while the session's holder container keeps the slice active (checked before each build), also sets the build's own `memory` limit, and refuses a client-supplied `cgroupparent`. The slice cap itself was load-tested by `make itest-oom` (30 Sep, containers; builds use the same kernel mechanism).

## 2026-09-29 · The OOM score margin (agent 900 → 500 on 30 Sep)

The kernel picks the process with the highest `usage + oom_score_adj × total / 1000`, where `usage` is RAM plus swap and `total` is the memory the kill is about: the cgroup's limit for a kill inside a cgroup, RAM plus swap for a host-wide kill.

- **29 Sep, agent 900:** inside the slice, 900 against a dev container's 1000 was worth 0.1 × 4400 MB = 440 MB. `make itest-oom` (Tim, 29 Sep) confirmed both sides: agent 1.2 GB with dev 3.9 GB, the dev container died; agent 3.0 GB with dev 1.6 GB, the agent died.
- **30 Sep, agent 500, created containers 1000.** With this host's numbers (RAM 9,360 MB, swap 24,576 MB, slice 4,400 MB):
  - **Inside the slice:** the gap is 0.5 × 4,400 = 2,200 MB. The dev container dies first unless the agent uses more than 2,200 MB beyond it. For agent 3.0 GB and dev 1.6 GB, the slice fills when the dev container is at about 1.3 GB: agent 3,072 + 2,200 = 5,272 against dev 1,330 + 4,400 = 5,730, so the dev container dies (margin about 450 MB). An agent near its 4 GB cap with a small dev container is still killed first (for example agent 3.6 GB, dev 0.7 GB: 5,886 against 5,100); that is the remaining case, reported by `make itest-oom` as information.
  - **Host-wide, against live services at 0:** `total` is 33,936 MB, so 500 is worth 16,968 MB. A live process is picked before even an idle agent only if its own RAM plus swap exceeds about 17 GB; RAM is 9.4 GB, so that needs more than 7.6 GB of it in swap. The model server holds 3.9 GB. agentbox containers never swap (`MemorySwapMax=0` on the slice, `--memory-swap` equal to `--memory` on the agent), so their usage is RAM only. Gate-created containers at 1000 are always ahead of live services (they would need a live process over 33.9 GB).
  - **Lower than 500 was not chosen:** a full guarantee inside the slice (agent at its 4 GB cap against any dev container) needs a gap of about 930 points, which would leave the agent at ~70 and worth only ~2.4 GB host-wide, less than the model server holds.
- `make itest-oom` now checks agent 3.0 GB with dev 1.6 GB as pass/fail (dev dies, agent survives) and checks the agent's `oom_score_adj` is 500.

## 2026-09-29 · The build cap check, and when a slice is idle

- **What:** `agentbox/buildcap.py` is the part of the step 5 gate that caps builds: before every build it requires the slice to be active (`systemctl --user` reports it active and its cgroup has a finite `memory.max`), refuses a client-supplied `cgroupparent`, drops the client's memory and CPU settings, and sets `cgroupparent` to `<slice path>/<session>-build` plus its own `memory`/`memswap` (so a build is capped twice: its own limit and the slice). `make itest` proves it against a real podman service: an inactive slice refuses the build, and an active one gives the `RUN` step the gate's limit in a cgroup under the slice.
- **Found:** systemd keeps a slice active once it has been used, even when empty. `agentbox.slice` is idle only after a boot (or a manager restart) until the first session, which is exactly when an unchecked build would run uncapped. The integration test uses a never-started slice name for the idle case, since stopping `agentbox.slice` would be a systemd change.
- **The window, stated plainly (30 Sep):** the only time a build could run uncapped is before any session exists. The gate only runs inside a session, and every session's containers sit in the slice, so whenever the gate is there to forward a build, the slice is active. The check before each build is the second line: it turns any case we have not thought of into a refused build instead of a silent uncapped one.
- **Build memory (30 Sep):** each build's own limit is the project's `build_memory`, default `2g` (compiled scientific Python and conda builds need more than 1g). It is refused at `ab project add` and at session start if it is not positive or is above the slice's `MemoryMax`.

## 2026-09-29 · Commit hooks are never skipped

- **What:** no commit uses `--no-verify`/`-n`, a `core.hooksPath` override, or `GIT_PRECOMMIT_CHECK_*=0`. The guard hook blocks all four, and the integration fixtures commit through the host's hook too.
- **Open:** the host's secret scanner (a global pre-commit hook) has no allowlist mechanism, so a false positive blocks a commit outright.

## 2026-09-29 · Step 2: session network and squid, as built

- **DNS:** podman's DNS on an `--internal` network answers `NXDOMAIN` for public names (checked with `example.com`, `pypi.org`), so it does not forward them and is not a way out. DNS stays on so the agent finds its proxy by name; the selftest keeps "direct DNS lookup of a public name fails" to catch a regression.
- **Networks:** `<session>-int` (`--internal`, `isolate=strict`: agent and proxy) and `<session>-egr` (`isolate=strict` bridge: proxy only). The proxy resolves names through the egress network's DNS.
- **Squid:** `docker.io/ubuntu/squid` pinned by digest (6.13), run with `--cap-drop=ALL --cap-add=SETUID,SETGID` (it drops to the proxy user), no-new-privileges, read-only root, tmpfs `/var/spool/squid`, `/var/log/squid`, `/run`, `/tmp` (all `notmpcopyup`), 256 MB, 256 pids, the agent's OOM score, in the slice. The pinger is off (it needs raw sockets). `via off` and `forwarded_for delete` keep the session's addresses out of outgoing requests.
- **Access log:** one line per request (time, client, method, destination `host:port`, status, server address, result), kept in `~/.local/share/agentbox/logs/<session>-proxy.log` when the session ends. Since 30 Sep (review #9) it holds destinations only: no URL paths or queries, which can carry data, and never headers.
- **IPv4-mapped IPv6:** squid normalises `[::ffff:192.0.2.10]` to `192.0.2.10` before the ACLs, so the private list needs no `::ffff:0:0/96` entry (which would have matched every IPv4 address). Tested: refused.
- **Result (make itest, 29 Sep):** in `locked`, `packages` and `open`, every proxied negative is `403`, the model endpoint and `api.anthropic.com` are allowed, `example.com` and `pypi.org` follow the mode, a project's `extra_domains` are allowed from `packages` up, CONNECT to a non-443 port and HTTP to a non-web port are refused, and direct attempts (LAN, model host, `example.com`, `1.1.1.1`) never connect. Two concurrent sessions cannot reach each other's agent or proxy.

## 2026-09-30 · Review of steps 1-2: what changed

The independent review (`docs/reviews/2026-09-30-steps-1-2.md`, annotated per finding) led to these changes; each has a test that failed before the fix.

- **Token at rest (#1):** `make itest` now runs Claude against a stub Messages API on `127.0.0.1` inside the sandbox that accepts the fake token, so Claude completes a turn and writes its post-authentication state; the state dir, backups, logs and run dir are then grepped for the token (none found: transcript, `.claude.json`, and Claude's own `.claude.json` backup are clean). The selftest itself now creates a container from the session's exact argv and checks podman's stored config for the token.
- **Committed secrets (#2):** git history cannot be masked without breaking git. The launcher now warns at session start with the masked file names found in the repo's history.
- **Host addresses (#3):** `host_addrs` (default `192.0.2.10`) is always refused, plus whatever is found at session start; with neither, the session refuses to start.
- **IPv6 (#4):** the networks are created with `--ipv6=false` explicitly; the selftest checks a proxied IPv6 literal fails. A `2000::/3` deny acl was rejected: squid's `dst` acl matches if any address of a name matches, so it would refuse dual-stack hosts.
- **Git dirs (#6, and a wider gap found while testing it):** every git directory inside a writable grant is protected, not only the root's: nested repos, `.git`-file targets, bare repos, submodules.
- **gc and teardown (#7, and a bug found while testing it):** `session.json` is written atomically; gc leaves a session alone while its agent runs, and removes orphaned proxies. Non-interactive sessions now tear down on SIGTERM/SIGHUP too (an interrupted `itest-oom` run had left a proxy running).
- **Mount destinations (#8):** `swap` entries must be plain file names; the argv audit now checks every mount destination is a clean path inside a grant or `/run/agentbox`.
- **Proxy log (#9):** destinations only (`host:port`); `strip_query_terms on` is explicit.
- **Not changed (#5):** `.envrc` and other files that run later are documented, not overlaid (reason in the review file and the design's filesystem policy).

## 2026-09-30 · A stale `claude-live` pass is flagged (decision #1)

- **What:** `make claude-live` (Tim, real token) records the commit it passed on in `tests/live/claude-live-pass.txt`, and only when no token-handling file has uncommitted changes. `make itest` ends with a warning when any token-handling file changed since that commit (committed, uncommitted or new): `agentbox/tokens.py`, `keys.py`, `session.py`, `hardening.py`, `backup.py`, `podman.py`, `adapters/`, `selftest/`, `tests/live/claude_live.py` (list in `tests/live/freshness.py`). No record also warns.
- **Why:** `claude-live` is the only end-to-end check with the real token; without a record nobody can tell whether it still describes the code.

## 2026-09-30 · Masked names in git history refuse the project until accepted (decision #2)

- **What:** `ab project add` refuses a project when the history of any git repo inside its grants (root, nested repos, `data_rw`, `data_ro`) holds a masked file name (`.env`, `.env.*`, `*.pem`, `*.key`, `secrets/...`, swap targets). The message names the files and says to rotate them. `--accept-history-secrets` registers it anyway and stores the names as `history_secrets_accepted`; `ab project accept-history-secrets <project>` does the same for a registered project. A session refuses a name that is in history but not accepted, before it creates anything. If git cannot read a history, the launcher refuses instead of guessing. `--with-secrets` sessions skip the check (they see the files anyway).
- **Why:** the warning alone (review #2) was easy to scroll past; the files are exposed to the agent in every session, so the choice belongs at registration, once, with the advice to rotate.

## 2026-09-30 · End-of-session scan also lists files that run later (step 5)

- **What:** besides the secret scan over the session's commits, the report lists changed files that run later on the host: `Makefile`, `package.json` scripts, `pyproject.toml`/`setup.py`/`setup.cfg` scripts and build hooks, `.pre-commit-config.yaml`, `.vscode/tasks.json`, `.envrc`, git config, and files that became executable. It informs; it does not block.
- **Why:** these are documented, not overlaid (review #5), so the report is where the reviewer finds them.

## 2026-09-30 · Provider API keys: one file each, exported like the Claude token (step 3)

- **What:** each pay-per-use provider key lives in `~/.config/agentbox/keys/<provider>` (0600, owned by the user, not a symlink; the directory is 0700), set with `ab keys set <provider>`, listed (names only) with `ab keys ls`, removed with `ab keys rm`. A key enters a session exactly like the Claude token: its file is bind-mounted read-only at `/run/agentbox/keys/<provider>`, and the session wrapper exports it as `AB_KEY_<PROVIDER>` just before exec. It is never on a command line, in podman's container config, in the generated model config (which names the variable), or in logs, state or backups. The selftest and `make itest` check all of these with fake keys, as for the token. A key file that fails the checks refuses the session rather than being skipped.
- **Only providers with a key are offered.** The OMP model config is generated from a keyless seed, `~/.config/agentbox/omp/models.yml` (same format as OMP's; the launcher refuses a seed holding `apiKey`, a credential-like header, or a `!command` value). A provider without a key file is left out. The local model server (`192.0.2.2:8080`) is always included, with its key if `keys/llama-cpp` exists; if the seed has no provider for it, a default `llama-cpp` entry is added. A key whose provider is not in the seed is not mounted.
- **Domains:** a keyed provider's API domains join the proxy's model allowlist, allowed in every egress mode (including `locked`):

  | Provider | Domains |
  | --- | --- |
  | `anthropic` | `api.anthropic.com` |
  | `openai` | `api.openai.com` |
  | `gemini`, `google` | `generativelanguage.googleapis.com` |
  | `openrouter` | `openrouter.ai` |
  | `mistral` | `api.mistral.ai` |
  | `groq` | `api.groq.com` |
  | `deepseek` | `api.deepseek.com` |
  | `xai` | `api.x.ai` |
  | any other | the host of its `baseUrl` (a name, not an IP); without one the provider is left out |

  A `baseUrl` host is added for a known provider too. A provider whose `baseUrl` is a private or LAN address other than the local model server is left out (squid would refuse it anyway).
- **Accepted risk, and why the key gateway stays deferred:** the agent can read the keys its session holds. `ab keys set` says so and asks for a key made only for agentbox, with a spending cap at the provider. With dedicated, spend-capped, revocable keys, the worst case is bounded by the cap, which is what the LiteLLM gateway would otherwise buy; it stays deferred until a key cannot be capped or scoped.

## 2026-09-30 · What the OMP session mounts from ~/.omp (step 3)

A whitelist, not "everything minus exclusions". Read-only, from the host's `~/.omp` (setting `omp_home`):

| Mounted | Why |
| --- | --- |
| `versions/<active>/` | The provisioned plugins, repos and pylibs. Plugin links written by `omp-env install` are absolute `/root/.omp/versions/<sha>/...` paths |
| `plugins`, `repos`, `pylibs` | Their symlinks resolved; each must point into the same `versions/<active>/` (otherwise refused, e.g. during an install) |
| `agent/config.yml` | OMP settings (design: read-only) |
| `bin/mags-codedev` | The MAGS-CodeDev CLI wrapper |
| `.cache/ms-playwright` | Playwright's Chromium, for Python tools in `pylibs` |

Each is refused if it is a symlink or resolves outside `~/.omp`. Never mounted: `agent/models.yml` and `models.yml.backup` (keys), `agent/.mcp.json` and `agent/mags-codedev.yaml` (may hold credentials; waiting on Tim), `agent/extensions/` (see the approvals entry), `agent/sessions` and every database, blob and terminal file (other projects' history), other `versions/`, `logs`, `run`, `cache`, `.cache/pip`, `puppeteer` (the image's Chromium is used instead), `stats.db`, `.omp-sandbox.json`, `.omp-env.json`, `gpu_cache.json`.

Per project, read-write and persistent: `~/.local/share/agentbox/<project>/omp/agent` at `~/.omp/agent` and `.../omp/logs` at `~/.omp/logs`. Generated per session, read-only on top: `agent/models.yml`, `agent/AGENTS.md`. `~/.omp` itself is a tmpfs owned by the agent (`notmpcopyup`), so `run/` and caches are real tmpfs, per session. Found by the step 3 itest: without it the runtime creates `~/.omp` root-owned as a parent for the mounts, and OMP fails with `EACCES: mkdir ~/.omp/run`.

**Proxy:** OMP runs on bun, whose fetch honours `HTTPS_PROXY`/`NO_PROXY`, so model calls, including those to `192.0.2.2:8080`, go through squid (itest: bun's fetch to the local model shows in the proxy log). OMP's own `PI_PROXY` is deliberately not set: it bypasses private ranges, so the local model would go direct and find no route.

## 2026-09-30 · The OMP image is derived, not rebuilt (step 3)

- **What:** `images/omp/Containerfile` builds `localhost/agentbox-omp` from Tim's `localhost/omp-env` (`make omp-image`). It opens `/root` to 0755 (bun lives in `/root/.bun`, and the session user is not root), links `/root/.omp` to `$HOME/.omp`, and adds `python-is-python3`, `debugpy` 1.8.22, Debian's `chromium` and the compose tool at 1.5.0. `omp-env` itself is unchanged. The podman client in the image is 4.3.1 (Debian bookworm), talking to podman 5.7 on the host; to be checked in step 5.
- **Browser:** OMP's browser tool uses `PUPPETEER_EXECUTABLE_PATH` (the image's Chromium) and passes a proxy to Chromium only through `PUPPETEER_PROXY`, so the session sets that to the squid URL too (an adapter's `proxy_url_env`).
- **Why:** OMP's own install stays the source of truth for extensions; the derived image only fixes what a non-root, read-only, proxied session needs. The apt lists are left in the image (about 20 MB): the guard hook matched the usual apt-lists cleanup line in the Containerfile text.

## 2026-09-30 · OMP approvals map to OMP's own flag, not pi-permission-system (step 3)

- **What:** approvals off → `omp --approval-mode=yolo`; on (lockdown) → `--approval-mode=always-ask`. OMP's `tools.approvalMode` defaults to `yolo`, so without the flag a lockdown session would never ask.
- **pi-permission-system** (`~/.omp/agent/extensions/`) is a third-party extension (npm `pi-permission-system`, MIT) that enforces allow/ask/deny policies per tool, bash command pattern, MCP server and skill from a `pi-permissions.jsonc` file, forwards subagent `ask` prompts to the main session, and has its own yolo toggle. It is a policy layer on top of OMP, not its approval switch. It is not mounted; whether to bring it in (read-only, with a policy per preset) is Tim's call.

## 2026-09-30 · Step 4: sockguard observe tier, as built

- **A podman service per session.** No podman API socket runs for vmuser (`podman.socket` is disabled, and enabling it is a systemd change). A session with podman access starts its own `podman system service --time=0` on `<run dir>/podman/podman.sock` (the run dir is 0700), records its PID, and stops it at teardown; `ab gc` stops it for dead sessions. A stop checks the PID's command line first (PIDs are reused). Only the sockguard container mounts that socket.
- **Sockguard 2.2.1, pinned by digest** (`docker.io/codeswhat/sockguard@sha256:3ae41b2f…`), per session: `--network=none`, keep-id as the user, `--cap-drop=ALL`, no-new-privileges, read-only root, 64 MB, 128 pids, the agent's OOM score, in the slice, labelled `agentbox.role=sockguard`. It listens on a 0600 socket in the run dir, mounted into the agent at `/run/agentbox/podman.sock`; `CONTAINER_HOST` and `DOCKER_HOST` point at it. Its JSON audit log is kept in `~/.local/share/agentbox/logs/<session>-sockguard.log`. The release signature is not verified yet (no cosign on the host); still an open item.
- **Observe = reads of the live stack only.** Visibility: `io.podman.compose.project=<compose_project>` (a new project setting, default the project name; `ab project add --compose-project`). Allowed, on both API surfaces: `_ping`, `version`, container list, inspect, logs, top and stats, and pod list/inspect. Everything else is denied, including exec on the live stack. Environments, mount paths, network and host topology are redacted. `insecure_allow_read_exfiltration` is on because logs and top need it; the visibility label bounds them.
- **Audit mode never runs in a session.** Sockguard's `mode: audit` forwards everything its rules would deny (visibility included), which would hand the agent the raw socket. "Audit first" is therefore a discovery test: a deny-all profile in audit mode, the test's own two compose stacks, and the observe commands. It found `podman --remote` needs exactly: `_ping` (both surfaces), `libpod/version`, `libpod/containers/json`, a container's `json`, `logs` and `top`, and `libpod/pods/json`. Those rules then run in enforce mode.
- **`podman stats` does not work under observe.** Its endpoint (`GET /libpod/containers/stats`) reports every container on the host with no label filter, and sockguard refuses it outright. Per-container stats via the Docker API (`/containers/<name>/stats`) are scoped and allowed; the session's notes tell the agent.
- **Tiers until the gate exists (step 5):** `observe` works. `exec` (tier or live) is refused at session start, because sockguard does not scope exec. `dev` (the `pods` preset) gives only its `live: observe` part, with a warning.
- **Selftest:** with podman access, it creates a stopped canary container in a compose project of its own (busybox, no network, the session's labels) and checks from inside the sandbox:
  - the list shows exactly the live stack;
  - inspect, logs, exec, stop and remove on the canary are refused;
  - create and pull are refused;
  - on the live stack, inspect is allowed with an empty environment and logs are allowed, while exec and stop are refused.

  The canary stands in for other projects, so the selftest never probes a real service. Without podman access, it checks that no socket is present.
- **Gate (`make itest`, step 4 module):**
  - The observe commands work under enforce and list only the live stack. `podman --remote exec/logs/inspect` on another project's container and `exec`/`stop` on the live stack are refused, as are `rm`, `run -v $HOME:/h` and `pull`. A raw API exec create on another project's container gets `403`.
  - The selftest passes for Claude (node client) and OMP (podman client).
  - No podman service or sockguard is left after teardown.

## 2026-09-30 · The credential rule (Tim)

This rule settles what may enter a sandbox. No protections are added beyond it.

- **LLM provider keys and the Claude token: accepted risk.** They enter as environment variables, as built (file → variable just before exec). If one leaks, Tim rotates it. Paid keys should be dedicated and spend-capped; `ab keys set` warns.
- **Every other credential never enters a sandbox through agentbox.** That covers GitHub tokens, home-server or service passwords, SSH keys and anything in MCP configs. The only way one gets in is a file Tim creates himself under `~/.config/agentbox/`.
- **The existing checks stay:** keys and the token are kept out of logs, state, backups and `podman inspect`, and the selftest and `make itest` check that.

## 2026-09-30 · OMP: user config files, pi-permission-system, the real ~/.omp layout

- **`.mcp.json` and `mags-codedev.yaml`** (the latter holds API keys on the host): never copied from `~/.omp`, never parsed or cleaned. If Tim creates `~/.config/agentbox/omp/mcp.json` or `~/.config/agentbox/omp/mags-codedev.yaml`, it is mounted read-only at `~/.omp/agent/.mcp.json` or `~/.omp/agent/mags-codedev.yaml`; he is responsible for what is in them (the credential rule). If neither exists, the session prints one line saying so and mounts nothing.
- **pi-permission-system:** not used. OMP's `--approval-mode` is the preset mapping; the extension is not mounted.
- **The real layout** (found by `make omp-live`, 30 Sep): `plugins -> versions/19760485e9c2/plugins`, while `repos` and `pylibs -> versions/c1b51fef8911/`. The earlier check that all three share one version refused it. Now:
  - each link's actual target is mounted read-only at `~/.omp/<name>`;
  - every version directory those targets live in is mounted whole at `~/.omp/versions/<v>`;
  - so is any version the plugins' own links or `package.json`/`omp-plugins.lock.json` point into, since `omp-env install` writes absolute `/root/.omp/versions/<v>/...` paths;
  - an unreferenced version (`legacy-...`) is not mounted.

  The session is refused only if a target is missing, or if the links change between session start and container start (an install or rollback running). `tests/ompfake.py` mirrors this layout, including a plugin linked by an absolute `/root/.omp` path.

## 2026-09-30 · Observe tier: logs off by default; the podman service in the slice

- **`observe_logs`** (project setting, `ab project add --observe-logs`), default false. Live-stack logs can hold secrets (an `apikey=` in a logged URL), and whatever the agent reads also goes to its model provider. With it off, sockguard's rules have no log endpoint at all. Inspect with the environment redacted stays on regardless. The `pods` preset's observe access follows this default.
- **Where the podman service runs:** until now as a child of `ab`, so in the launcher's own cgroup (the terminal's session scope), outside `agentbox.slice`. It now starts with `systemd-run --user --scope --slice=agentbox.slice --unit=<session>-podman-<start>`. That is a transient scope, not a configuration change: systemd-run registers the scope and execs podman in place, so the PID `ab` holds is the service's. Its memory and tasks count against the slice. When `cgroup_parent` is empty (tests without the slice), it is a plain child.
- **gc of orphaned services:** `ab gc` scans `/proc` for `podman system service` processes whose socket is in a session run dir under this `AB_RUN_DIR`. It stops each whose session is not alive and was not left alone because its agent still runs, even when the run dir and containers are already gone. Tested by killing a launcher with SIGKILL, removing its agent and run dir, then running `ab gc`.

## 2026-09-30 · Each session's kept logs have their own file

- **What:** proxy and sockguard logs are kept as `<session>-<start time>-proxy.log` / `-sockguard.log`, created exclusively (a second teardown of the same session leaves the file alone).
- **Why (bug found by `make claude-live`, 30 Sep):** session names are reused once a session ends. The second session's proxy log was appended to the first one's file, so claude-live showed "(none)" for session 2, and its denied list proved nothing. `claude-live` and `omp-live` now FAIL when a session that answered has an empty proxy log. The step 2 itest runs two sessions with the same name and checks each has its own non-empty log.

## 2026-09-30 · Sockguard's signature: `make verify-sockguard`

- **What:** Tim installs cosign v3; `make verify-sockguard` runs `cosign verify` with the identity sockguard's docs give (`release-from-tag.yml@refs/tags/*`, issuer `token.actions.githubusercontent.com`). It tries the pinned digest first, then the image's other repo digests, because the signature may sit on the multi-arch index rather than the platform manifest pinned here. It says which one verified; if that is not the pinned one, the pin moves to it. Without cosign on PATH, it says so and fails.
- **Result (Tim, 30 Sep):** the pinned digest `sha256:3ae41b2f…` verified against the release workflow identity. The pin stays.

## 2026-09-30 · Agent images carry podman-remote 5.7.0 and the compose tool 1.5.0

- **What:** the OMP image's Debian podman (4.3.1) is replaced as the client, not just checked. Both agent images get podman-remote 5.7.0, static, at `/usr/local/bin/podman`, first on PATH. The server on the host is 5.7.0. The download is checked by the build's `ADD --checksum=sha256:0d1759e3…`, the value from the release's own `shasums` file, which I verified against the download on 30 Sep. The version and checksum are set once in the Makefile (`PODMAN_REMOTE_VERSION`, `PODMAN_REMOTE_SHA256`) and passed to both builds.
- **Claude image:** `localhost/claudecode` had no podman, python or curl, so it now has a derived image too, `localhost/agentbox-claude` (`make claude-image`). It adds podman-remote, python3 and the compose tool 1.5.0 (pip, the host's version). The Claude adapter uses it; `claudecode` itself is unchanged.
- **Checked:** `make itest` (step 4) runs `podman --remote version` and `podman-compose version` through sockguard in both images, and fails if the client's major version differs from the server's, if `podman` is not `/usr/local/bin/podman`, or if the compose version differs from the host's. Both adapters list `podman` and `podman-compose` as required tools, so every selftest checks they are present.
- **Why:** step 4 saw the 4.3 client lose sync on a logs stream from the 5.7 server; step 5 (creates, builds, compose) should not run on a mismatched client.

## 2026-10-01 · Review of steps 3-4: what changed

The review (`docs/reviews/2026-10-01-steps-3-4.md`, annotated per finding) led to these changes. Each one has a test that failed before the fix, except where noted.

- **Observe narrowed (#1 HIGH, #4):**
  - libpod inspect leaked the live stack's `env_file` and `environment:` values through `CreateCommand`, and another project's pod was readable.
  - Observe now allows container lists, Docker-API inspect, per-container stats and (with `observe_logs`) logs. No libpod inspect, `top` or pods.
  - `podman inspect`, `top` and `pod ps` no longer work under observe; the session notes give the curl alternative.
- **Approvals in lockdown (#2):**
  - Claude: no pre-trust or bypass acceptance when approvals are on, and a read-only managed policy (bypass mode disabled, only managed hooks and permission rules).
  - OMP: the persistent agent dir's code-loading places are covered read-only and empty.
  - Open for Tim: OMP's repo-provided extensions, hooks, tools and MCP in lockdown (accept, or `--no-extensions` and lose the plugins).
- **`~/.omp` targets (#3):**
  - Each must be exactly `versions/<v>/<name>`, with `<v>` a real directory; version directories are re-checked at container start.
  - Refused if a credential file in `~/.omp` is hard-linked, or a mounted repo's git config has credentials in a URL.
- **Raw podman socket (#6):** the service moves to `<run>/services/<session>/`, outside the mountable session run dir; the argv audit refuses any socket as a bind source except sockguard's.
- **Defaulted compose project (#7):** the stack's containers must come from inside the project root; an explicit `compose_project` is trusted.
- **Images (#8):** pip installs pinned with hashes (`--require-hashes`); the OMP build fails on credential-like files in `/root` before opening it.
- **gc on first use after boot:** implemented (the design claimed it). The first `ab run`, `ab selftest` or `ab ls` after a boot runs it, keyed to the kernel's boot id.
- **Not changed:**
  - #5: not reproduced. OMP's 400 dumps hold no key; the test stays.
  - #9: rejected under the credential rule. The "never in logs" checks cover accidental leaks; an agent can always send its own key somewhere.

## 2026-10-01 · `make install`

- **What:** `make install` (run by Tim) writes `~/.local/bin/agentbox`, a two-line launcher for this checkout marked as ours, and `~/.local/bin/ab`, a symlink to it (`BINDIR=` to change).
  - It refuses to overwrite an `ab` or `agentbox` that is not ours; ApacheBench installs `ab`, and so would a hand-made wrapper.
  - It notes when another `ab` on PATH shadows its own, or is shadowed by it.
  - `README.md` has the setup steps.

## 2026-10-01 · Step 5: the host-side gate and the dev tier, as built

- **Layout.** Dev tier (`podman = {tier = "dev"}`; the `pods` preset):
  - The agent's `/run/agentbox/podman.sock` is the **gate** (`agentbox/gate.py`, a Python process per session, run like the podman service in a scope under `agentbox.slice`, stopped at teardown, found by `ab gc` if orphaned).
  - The gate forwards to a second, **dev sockguard** with owner isolation (`ownership.owner=<session>`, label `agentbox.dev-owner`). That sockguard forwards to the session's podman service.
  - The gate reads labels from the podman service directly, for its own checks only.
  - With `live = "observe"` too, the live stack's read-only sockguard is a second socket, `/run/agentbox/podman-live.sock` (`AB_PODMAN_LIVE`). That replaces the design's single socket: one sockguard cannot show the live stack and the dev stack at once (visibility labels are ANDed).
- **The gate's rules** (unit tests in `tests/unit/test_gate.py`, real podman in `tests/integration/test_step5_gate.py`):
  - **Creates** (libpod and Docker API):
    - pinned to `<session>-int`, network aliases kept so compose service names resolve;
    - refused: published ports, privileged, added capabilities and devices, host or container namespaces, binds outside the project's grants, a client cgroup parent;
    - restart policy dropped, `systemd` mode off;
    - labels stamped (`agentbox.dev-owner`, `agentbox.role=dev` and the session labels);
    - cgroup parent `agentbox.slice`, 1 GiB and 1024 pids unless set, OOM score 1000;
    - lower-case proxy variables added.
  - **Pods:** a pod with an infra container is pinned the same way. One without (podman-compose's default) has no network of its own: its containers are pinned individually, and their membership of it is dropped, since it shares nothing.
  - **Networks** are created internal and labelled. **Volumes** are labelled; driver options (bind-backed volumes) are refused.
  - **Builds:**
    - `RUN` steps join the holder container's network namespace. The holder's PID is checked against its own container ID in its cgroup path, read twice per build.
    - The client's namespace options are dropped except `user`, and so are its security knobs: seccomp, AppArmor, isolation, id mappings and the rest.
    - The build never pulls, is capped by `buildcap`, and gets the proxy as build args.
  - **Pulls:** allowed only from docker.io, ghcr.io, lscr.io and quay.io; short names become docker.io names.
  - **Named resources:** every request naming a container, pod, volume or network must name one with this session's dev labels. That keeps the agent's own container, the proxy, both sockguards, the holder, other projects' containers and the live stack out of reach.
  - **Exec sessions:** they can be used only if the gate created them.
- **Proxy variables.**
  - The **agent** keeps both spellings of the proxy variables; **dev containers** get the lower-case ones only (sockguard refuses case-variant duplicate keys in a create body). curl, wget, Python and Go read lower case.
  - `no_proxy` covers the session subnet and `.dns.podman`.
  - **Known limit:** a client that applies the proxy to a bare service name (`http://web:8080`) asks squid, which cannot resolve it. The agent uses `curl --noproxy '*'`, as the session notes say. For services calling each other over HTTP by bare name, this is the step 5 review's call.
- **Masks are now an empty read-only file, not `/dev/null`.** A character device in the project tree made a rootless `podman build` of that directory fail (`operation not permitted`; found by bisecting the build context). Every mask is now a read-only bind of one empty 0444 file in the session's run dir; the audit requires those mounts to be read-only.
- **Dev sockguard config.**
  - A profile has its own `request_body` policy and does not inherit the root's; found when every pull was refused. The policy now sits in the profile.
  - Blind writes are acknowledged, because exec takes any command; the gate scopes exec to the session's dev containers.
  - The rules were checked with an audit-mode discovery run of compose up and down, run, exec, logs and build.
  - Not allowed: image deletion, archive, export, commit, checkpoint/restore, kube, secrets, prune.
- **Teardown** removes the session's dev containers, pods, volumes and networks, including anonymous volumes (`rm -v`, since 1 Oct; before that they survived, review step 5C M1); dev data does not persist between sessions. Built images stay in the store (labelled with the session).
- **End-of-session scan** (`agentbox/scan.py`):
  - **At start:** HEAD, changed files, executables and git config of every repo in the writable grants.
  - **At the end, it reports:**
    - possible secrets in the lines the session's commits added. The pattern is the host pre-commit hook's own regex, read from the hook at run time, in the same `grep -E -i` engine, with its `scanner:allow` marker ignored. The scan carries no copy of the pattern: without a hook it says the secret scan was skipped. Matches are shown by their first 12 characters only.
    - changed files that run later on the host;
    - files that became executable;
    - changed git config.
  - It prints a summary when something is found, keeps the full report as `<session>-<start>-scan.log`, and never blocks.

## 2026-10-01 · OMP repo code in lockdown (Tim's decision 1)

- **Checked first:** can OMP switch off only repo-local extensions, hooks, tools and MCP servers? No.
  - Its native loader reads the repo's `.omp/` and `~/.omp/agent` together, with no project-only setting.
  - The only project switch is `mcp.enableProjectConfig`, for MCP.
- **So, in lockdown only:**
  - OMP runs with `--no-extensions` (this drops Tim's plugins in lockdown);
  - a read-only overlay (`~/.omp/agentbox-lockdown.yml`, passed with `--config`) sets `mcp.enableProjectConfig: false`;
  - every repo code location that exists at session start (`.omp/{extensions,hooks,tools}`, `.omp/mcp.json`, `.omp/.mcp.json`, `.claude/{extensions,hooks,tools}`, `.mcp.json`) is covered empty and read-only.
- **The covers are needed:** `--no-extensions` does not stop a repo's custom tool.
- **Test** (`test_review_1001.test_omp_repo_code_does_not_run_in_lockdown`): code planted in all of those places.
  - With approvals off (the control), the OMP extension, OMP hook, Claude hook and OMP tool ran.
  - In lockdown, none ran.
- **Other presets:** unchanged.
- **Note for Tim:** the covers alone might keep repo code out while leaving the plugins on. Not done; `--no-extensions` stays as decided.

## 2026-10-01 · `no_proxy` in dev containers (Tim's decision 2)

- **What:** the gate sets `no_proxy` (lower case; sockguard refuses case-variant duplicates) in every dev container to `localhost`, `127.0.0.1`, the session subnet, and the names and aliases of the dev containers already on the session network, plus the container's own. The session's infrastructure (agent, proxy, holder) is not listed. A value the compose file sets wins. No squid changes.
- **Session notes:**
  - if a service-to-service call still goes to the proxy, add the name to `no_proxy` in that service's compose `environment:`;
  - some clients ignore `no_proxy` (busybox `wget`: use `-Y off`). Found in the itest: busybox `wget` went to the proxy with `web` in `no_proxy`, and reached `web` directly with `-Y off`.

## 2026-10-01 · Session-built images (Tim's decision 3)

- **What:**
  - Builds carry `agentbox.project` and `agentbox.session`, stamped by the gate.
  - `ab gc` removes a project's session-built images (`agentbox.role=dev`) older than `image_keep_days` (7), except the newest image carrying each tag. With podman a tag points at one image, so in practice old untagged rebuilds go and each tag's current image stays.
  - The removal is never forced, so an image a container still uses stays.
  - `ab kill` leaves images alone.

## 2026-10-01 · Guard changes and false positives (Tim's decision 4)

- **What:**
  - Any edit to `.claude/` goes in its own commit prefixed `guard:`, with the reason, and is listed in the report.
  - When the guard blocks a false positive, it is reported.
  - The builder does not route around a block unless the blocked text is prose or test data, and says which.

## 2026-10-01 · The gate checks field spellings and what podman stored (builder's finding)

- **Found:** the step 5 review stopped before its findings. Item 7 of its brief (podman matches JSON field names case-insensitively) was cheap to check, so the builder checked it.
  - A libpod create body with `"PortMappings"` instead of `"portmappings"` passed the gate and the dev sockguard. Podman created the container with `0.0.0.0:18081` published (create only, never started, in a test).
  - `CAP_ADD` was caught by sockguard; ports were not.
- **Fixed in the gate, two ways:**
  - **Before forwarding:** it refuses a JSON object holding two keys that differ only in case. It renames every field it knows to its exact spelling, per body kind, before checking.
  - **After every container or pod create:** it inspects what podman stored and removes the container or pod, then refuses, on any violation. It checks: published ports, privileged, added capabilities, devices, host/`ns:`/foreign `container:` namespaces, networks other than the session's, binds outside the grants, cgroup parent, restart policy, OOM score, dev labels. That closes this class of parsing differences, not just case.
- **Tests:**
  - `test_gate.SpellingAndVerification` (unit);
  - `test_step5_gate.test_c_refusals`: four case-variant bodies through the real gate, all refused, nothing created.

## 2026-10-01 · Step 5 audit: A1, A4, B, C fixed; mounts and privilege by field table (builder)

Findings and responses are in `docs/reviews/2026-10-01-step-5{A1,A4,B,C}.md`; the field table is `docs/reviews/2026-10-01-step-5-coverage.md`. Deviations from the design as it stood:

- **Create bodies are allowlisted.** Every top-level field of a libpod create, pod create, network create and volume create must be one the gate knows; an unknown field is refused. The field list came from capturing podman-remote's own requests: a local proxy answered every create with 500, so nothing was made. The capture found host-reaching fields the gate had passed through:
  - `oci_runtime` (a host binary run as the runtime);
  - `conmon_pid_file`, `log_configuration.path`, `healthLogDestination` (host files written);
  - `init_path`, `base_hosts_file`, `rootfs`, `overlay_volumes` (host paths read or mounted);
  - `env_host` (the podman service's whole environment: 76 variables on this host);
  - `secrets`/`secret_env`, `dependencyContainers`, `volumes_from`;
  - `volumes[].Options` with `volume-opt=` (creates a bind-backed volume implicitly);
  - `seccomp_policy=image`, `cgroups_mode=disabled`, `resource_limits.unified`, and `run.oci.*` annotations (crun's `keep_original_groups`).
  - All are refused now.
  - The allowlist was checked against both podman clients in use: the host's and the one in the agent images (both 5.7.0). The image's client also sends `volatile` on every create, which the first itest run caught (compose up refused). It is allowed: it only skips storage syncing.
- **The gate keeps its own record of checked objects** (`verified`). A container, pod, volume or network is usable only after its post-create check passed. This answers A4's timing question (see the A4 response).
- **Start is checked too (found 1 Oct, A2 replacement):** podman resolves a bind source when the container *starts*. A project directory swapped for a symlink after create was mounted at start with the symlink's target, and no race was needed. Start, restart and init now re-check the container from what podman stored, re-resolving bind sources. After the start, the gate reads `/proc/<pid>/mountinfo` and removes a container whose binds came from outside the grants. **Residual (for Tim, below):** a swap timed between the gate's check and the runtime's mount is caught only after the fact.
- **Limits:** explicit memory and pids limits must be positive and at most 4 GiB and 4096 per container (`memory_max`, `pids_max`). Swap is off for dev containers (swap = memory). A client OOM score other than 1000 is refused (it used to be overwritten).
- **Not supported in the dev tier, refused by the gate with a reason.** Sockguard refuses each of these anyway, so nothing that worked before stops working:
  - **Docker-API container creates:** sockguard refuses the forced `HostConfig.CgroupParent`, and without it the container would leave agentbox.slice. Compat creates never worked through the gate; nothing had exercised them end to end. podman and podman-compose use the libpod API.
  - **Pods with an infra container:** sockguard's owner policy cannot resolve pods (pod inspect through it is 404), and it refuses any container that names one.
  - **Sysctls:** sockguard refuses all of them.
  - The gate's checks behind the first two stay, behind config flags `compat_creates` and `infra_pods` (both off), and are unit-tested.
- **Network create:** no options at all. Sockguard refuses network options, so `isolate=strict` cannot be set on agent-made networks. They are internal, and nothing can attach to them: containers are pinned to the session network, and connect is refused.
- **Volume labels:** podman's libpod volume API reads `Label`; the gate had been stamping `Labels`, which that API ignores. It now stamps the right key per API and checks the stored labels after create.
- **Builds:**
  - the query must use known keys;
  - tags must be `localhost/` names, never `agentbox*`, and never a name an image outside this project's dev builds already has;
  - secrets come only from the context.
  - The session's podman service gets its own `TMPDIR` (`<data>/tmp/<session>`, removed at teardown). buildah keeps `RUN --mount=type=cache` there, so a session's cache is never shared with the host's builds; this was checked on this host.
- **Paths and framing:** the gate's own deny list (push, commit, kube and the rest), canonical paths, no pipelined requests, and no ambiguous framing.
- **End-of-session scan:**
  - git runs only in repos whose metadata is unchanged since the start, hardened as described in the scan's docstring;
  - changed files are found by content hash;
  - commits are scanned on all refs;
  - the scan and log keeping run in the module teardown, so `ab kill` and `ab gc` do both, and the scan can no longer stop a teardown.
- **OMP lockdown** covers the project's `.omp` whole, plus Claude's settings files.
- **For Tim (residual, high; decided later the same day, see "Bind sources" below):** the start-time race. A session can swap a bind source between the gate's start check and the runtime's mount. The swapped mount is then detected from mountinfo and the container removed, but its process has already run. The options:
  1. **Accept,** with detection and removal as now.
  2. **Bind only the grant roots themselves.** No sub-path binds; the agent cannot replace a grant root. This breaks compose files that bind `./data`.
  3. **Rewrite sub-path binds** into a gate-made volume over the grant root plus a `SubPath`. podman resolves the sub-path inside that root, so a symlink cannot leave it; this wants a check of podman's sub-path handling first.

## 2026-10-01 · Bind sources: sub-paths through a grant volume (Tim: not option 1; option 3 if podman holds)

- **Decision (Tim):** the start-time window is not acceptable. It could mount any host path (~/.ssh, the token file, live `.env` files) into a process the agent controls, and removing the container afterwards is too late. First option 2 (grant roots only), then option 3 only if podman stays inside the volume in every case.
- **Option 2, done first:** only a grant root itself may be bind-mounted. A grant root is a mount point in the agent's container, so the agent cannot replace it.
- **Option 3, evidence on this host** (podman 5.7.0, 1 Oct; throwaway `abt-` volume and containers under /tmp):
  - **Setup:** a local volume with `type=none,o=bind,device=<root>`, mounted with `subpath=`. podman resolves the sub-path with `securejoin.OpenInRoot` (`openat2`, resolution confined to the volume).
  - **Symlinks pointing out of the root,** relative (`../outside`) and absolute, present at create: refused (`no such file or directory`).
  - **Sub-path a directory at create, swapped for a symlink out before start:** refused at start, for relative and absolute targets, and when the swapped part is an intermediate component (`mid/b` with `mid` swapped).
  - **A symlink inside the root:** followed, and it stays inside.
  - **Race:** 150 starts while a loop flipped the sub-path between a directory and a symlink out. 32 saw the inside file, 118 were refused, none saw the outside one.
  - **Control:** the same race against a plain sub-path bind escaped in 21 of 60 starts.
  - **Removing the volume:** removing the bind-backed volume, both while a container used it and after, left the root's files in place.
  - **Through the real gate:** `test_step5_fields.test_bind_sub_path`. A sub-path bind works; the same path swapped for a symlink out before start is refused by podman (500, `securejoin.OpenInRoot ... no such file or directory`) and never shows the outside file.
- **So option 3 is in:**
  - A container's bind of a path below a grant root becomes a `SubPath` of the gate's own bind-backed volume over that root. That volume is named `<session>-grant<n>`, created on the raw service and labelled role `grant`, so the agent can name it in no request.
  - Mount options carry over where a volume accepts them (`ro`, `z`, `U`, ...); propagation and `rbind` are dropped.
  - A grant root itself is still a plain bind.
  - After create, a bind must be a grant root, and a grant volume's device must be one. After start, mountinfo must show the root, or a path inside it for a grant volume.
- **Pods and Docker-API creates keep option 2** (sub-paths refused): pods with an infra container and Docker-API creates are refused anyway, and infra-less pods' mounts are rare.

## 2026-10-01 · Dev-tier image allowlist (Tim, A4 low)

- **What:** the images the dev tier may use are restricted.
  - **Run:** a container's `image` and `image_volumes`.
  - **Build:** every image the Containerfile names (`FROM`, `COPY --from`, `RUN --mount=...,from=`).
- **Allowed:** an image with a name from an allowlisted registry (docker.io, ghcr.io, lscr.io, quay.io), an image built in this session, or a name matching the project's `dev_images` patterns (`ab project add --dev-image 'localhost/myapp:*'`). Any other local image, such as another project's build or a live stack's own `localhost/` image, is refused.
- **Builds:**
  - **Spooling:** the gate spools the build context to the session's TMPDIR (8 GiB at most) and reads its Containerfile(s) before forwarding.
  - **ARG substitution:** ARG defaults and build args are substituted. A reference the gate cannot resolve is refused. (Scoping as the builders do it since 22 Nov: see that day's entry.)
  - **Not images:** stage names, stage numbers and `scratch`.
  - **Heredoc bodies** are skipped.
- **Consequence:** an image this project built in an *earlier* session is not usable by default, because it is not "the session's own build". A compose service whose image already exists is refused until it is rebuilt or listed in `dev_images` (for example `localhost/<project>-*`). That is Tim's default as given; widening it to the project's own earlier builds is a one-line change if wanted.

## 2026-10-01 · The local model selftest line is SKIP when the model is off

- `proxied local model ... allowed` is a SKIP, with the reason, when `192.0.2.2:8080` does not answer from the host. It is the same host-side check the direct cases already use. When the model answers, the line is a real check.

## 2026-10-02 · A project's own builds are the gate's record, not labels (Tim)

- **What:** the dev tier may run or build from an image that this project built through the gate in any session, not only the current one.
  - **The record:** which images those are is the gate's record, `<data>/built-images/<project>.json`. Each image ID was taken from the last line of a build reply the gate forwarded itself (podman 5.7 ends a successful libpod build with the full image ID; checked 2 Oct). It is written under a lock.
  - **Labels:** a label on an image does not count, here or for build tags. An image carrying this project's labels but built outside the gate is refused, for running, for building from it, and for taking its tag (`test_review_step5.Images`, `test_step5_fields.test_image_forged_label`).
  - **gc:** `ab gc` drops an image ID from the record when it removes the image.
- **Replaces:** "this session's own builds" (decided 1 Oct), and the label checks for build tags (A4-G8).

## 2026-10-02 · Selftest egress failures are diagnosed, not retried (Tim)

- The probe reports the time each proxied check took.
- When a proxied check fails, its result gets three things:
  - the proxy's access-log lines for that host, from the session's kept proxy log;
  - the DNS answer for the host, resolved from the host;
  - the time the DNS lookup and the check took.
- The same goes to `<logs>/<session>-<start>-selftest-diag.log`.
- There are no retries. This is for diagnosing the 1 Oct flake: three proxied CONNECTs unanswered in one step-4 selftest, which passed alone and in a full rerun.

## 2026-10-02 · What real podman-compose needed (the trial)

The trial's agent could not run an image it built. The itests had passed with hand-built requests while real compose failed. `test_step5_compose` now runs a real compose workflow through the real gate, and these fixes made it pass:

- **Builds reach the proxy.** A build's RUN steps run in the holder's network namespace with their own resolv.conf, where the proxy's container name does not resolve.
  - The gate passes the proxy by its IP, as build args in both spellings (buildah gives these predefined args to RUN steps as environment).
  - It sets the build's DNS server to podman's resolver on the session network's gateway.
- **The project's own images can be run.** `podman run` and compose pull with `policy=missing` before every create. A pull of an image that is already present, and that the dev tier may use (in the gate's build record, or listed), is answered by the gate (`{"images": [id], "id": id}`) and never forwarded.
- **Start no longer trips over podman's own annotations.** podman adds the stop signal and stop timeout as annotations: `org.opencontainers.image.stopSignal`, `org.systemd.property.KillSignal`, `org.systemd.property.TimeoutStopUSec`.
  - The post-create and start checks accept exactly the values podman derives from the container's own config.
  - They also accept the image's own annotations, compared by value.
  - `run.oci.*`, `org.systemd.*` and the other runtime-changing prefixes stay refused, even from an image.
- **`depends_on` (`--requires`)** is allowed when every named container is this session's and passed its check. The gate passes them by ID, and the post-create check requires the stored dependencies to be checked containers.
  - **Note (updated 6 Oct):** `prepare_start` now initialises and checks each dependency too (and holds its lock), so a dependency podman would start is checked, not just trusted from create time.
- **`NO_PROXY` and `no_proxy`** are two variables. The case-duplicate check now applies to JSON field names only, not to keys of data maps (env, labels, annotations, ...).
  - The dev sockguard still refuses an env object with two keys that differ only in case, so the gate moves the second spelling into `envmerge` (`KEY=VALUE`), which podman sets the same way.
  - A value containing `$` would be expanded there, so that one case is refused with a message.
- **A missing container, pod, volume or network is answered 404,** as podman would. Compose asks whether things exist before it creates them, and the gate's 403 broke that.
- **Pods:** the dev sockguard's owner policy cannot resolve pods (compose's `pod rm` failed and `down` left the pod).
  - For a pod that is this session's (labels and the verified record, checked first), the gate sends these operations to the podman service itself: inspect, exists, top, start (after its per-member checks), stop, kill, restart and remove.
  - Teardown (what `ab kill` runs) removes a pod left behind.
  - Both are tested in the compose itest.
- **Images:** curl and python3-venv are added to agentbox-claude and agentbox-omp.
- **Unchanged:** compose `down` still asks to delete the session network and is refused. `down` succeeds anyway.
- **Found by the full itest runs after these fixes:**
  - **A race in the build record.** The gate wrote a build's image ID after the client had the whole reply, so a build started right away (the same tag again) could be refused. The ID is now recorded as soon as it passes through the gate, before the client sees the end of the reply.
  - **Kept proxy logs now include squid's stderr (cache.log)** when the proxy handled any request. It says why an upstream connection failed: one full run had squid answer 503 to a build's CONNECT to pypi.org. That is the egress watch item in progress.md.

## 2026-10-02 · Review of 785ee15 and trial 2 (Tim)

The review's responses are in `docs/reviews/2026-10-02-785ee15.md`.
- **H1, the build record:** only the final ID of a build reply is recorded, before the client sees it, and only for an image this session labelled and created during the build.
- **Pods:** pod operations go to the podman service by the checked ID.
- **Case-duplicate exemption:** keyed by path.
- **Status codes:** "not this session's" answers like "missing" (404).
- **Audit trail:** the gate log is the only record for pod operations sent to the podman service; sockguard does not see them.

From trial 2:
- **Short image names:** podman-compose builds `localhost/<project>_<service>` and runs the short name. A short name whose `localhost/` image is in this project's build record now resolves to it: a pull is answered locally, a create is rewritten to the full name, and a build `FROM` it is checked as that image. Tested in `test_step5_compose` (no `image:` line).
- **The agent's own HTTP calls:** they went to squid because its `no_proxy` lacks the service names, and requests ignores CIDR entries. podman's DNS answers `<service>.dns.podman` on the session network, and the agent's `NO_PROXY`/`no_proxy` already held `.dns.podman`. curl and Python's urllib reach `web.dns.podman` directly, and squid never sees it (`test_step5_compose`). The session notes now tell the agent to use `<service>.dns.podman`.
- **Agent memory:** it persists per project across sessions, and stays.
  - **Scan:** the end-of-session scan lists the memory, instruction and settings files of the agent state that changed, with a diff. Credential-like files are listed by name only; transcripts are not read. The start snapshot is taken after agentbox seeds the state, so its own notes are not a change.
  - **Reset:** `ab project reset-state <project>` moves a project's agent state to `<backups>/<project>/agent-state-<stamp>`. It asks first (`--yes` skips the question) and refuses while a session runs.
  - **Lockdown:** sessions use an empty per-session state (`<data>/ephemeral/<session>`), removed at teardown.
- **`ab preview` is built.**
  - **Forwarder:** `ab preview <session> <service>:<port> [--port N]` starts a forwarder container (busybox `nc -lk -e`) on the session's internal network. It publishes `127.0.0.1:N` only (a container on an internal network can publish on loopback; checked on this host), never 0.0.0.0 or a LAN address.
  - **Target:** only a running dev container of that session can be previewed.
  - **Removal:** the forwarder carries the session's labels, so the session's teardown, `ab kill` and gc remove it. `ab preview <session> --stop` removes it earlier.
  - **From the desktop:** `ssh -N -L N:127.0.0.1:N <host>`. Tested in `test_step6_preview`.

## 2026-10-05 · The egress flake, measured (Tim: top priority before the first real project)

- **Tool:** `make egress-soak` (`tests/soak/egress_soak.py`). One packages-mode session (example.com as an extra domain); 300 sequential and 10 workers x 30 parallel requests through its squid to pypi.org, files.pythonhosted.org, registry.npmjs.org, github.com and example.com. It reports failures and p50/p95/max per host and phase (client side), and per host and upstream address family (squid side, from its access log), plus squid's cache.log errors and its cgroup memory and CPU.
- **squid's access log** now also records its total time and DNS time per request (`%tr %dt`, appended, so the existing parsers are unchanged), and `buffered_logs off`.
- **Idle (5 Oct):** 600 requests, 0 failures. Every upstream connection squid made was IPv4 (no IPv6 attempts). Sequential p95 about 250-300 ms; parallel p95 1.3-2.3 s, max 3.4 s.
- **During `make itest` (5 Oct):** 600 requests, 0 failures, all IPv4. Parallel max 5.4 s. squid: memory about 118 of 256 MiB, CPU at most 4.7%, no memory events. That itest run passed in full.
- **The same parallel requests straight from the host** (no agentbox, squid or podman): no errors, but the same tail, max 5.2 s, 89 of 300 over 900 ms, clustered near 1, 2, 4 and 5 s. That points to retransmitted connection attempts on this host's uplink.
- **Conclusion:**
  - **Not IPv6:** squid never used it.
  - **Not squid's resources:** memory and CPU were far from their limits, so nothing about squid's memory or the tests' parallelism needs changing.
  - **What the evidence shows:** the latency tail is the host's own network. The earlier failures (20 s probe timeouts, a pypi 503 during a build, Chromium) match rare, longer stalls of that kind. None was reproduced in 1,200 soak requests or in the full itest runs.
  - **No fix applied.** There was nothing in agentbox to fix. Next time the failing line will carry squid's log line with its upstream address, total and DNS time, plus its cache.log.

## 2026-10-05 · Covers are enforced at the gate, not only in the agent's mount namespace (critical)

Found by the first real-project session (spec: `docs/agentbox-masked-paths.md` in that repo, §6.2). The agent's
read-only and empty covers — secret masks, `.git/hooks`, `.git/config`/`config.worktree`, compose-file covers,
the OMP lockdown covers, and the `.env` dev-swap — live in the agent container's own mount namespace. A
container the agent starts through the gate does not have them: a `-v` of the whole project root gave a
writable bind with the covers absent, so a root container could read and write anything under the grant,
including a live database and `.git/hooks`. The existing cover tests only checked from inside the agent's own
container (the spec's §5.1), so they missed it.

- **Fix (gate).** The session passes the gate a `covered` list: the real host path of every mask/cover in the
  mount plan (mask and tmpfs covers; read-only binds inside a grant that are not a grant themselves; the
  `.env` dev-swap, where the bind's destination differs from its source) plus the adapter's project covers.
  For every bind the gate forwards — a grant-root bind, a sub-path (which becomes a grant-volume SubPath), and
  the compat `Binds`/`Mounts` forms — it canonicalises the source and refuses if it resolves onto, under, or
  over any covered path. So binding the whole project root is refused (it contains covers), binding `data/`,
  `.git`, `.git/config` or `.env` is refused, and a sibling like `dev/data` is allowed. The after-start
  mountinfo check maps a grant-volume's mounted path back to a host path and refuses it too, in case a symlink
  swap redirected a SubPath onto a cover (the grant volume resolves SubPaths in-root, so a swap stays in the
  root but could otherwise land on `data/`).
- **A cover-free grant can still be bound whole.** Only grant roots that contain a cover are refused; a
  read-write grant with nothing covered under it binds directly. The field test adds such a grant for its
  allowed bind case.
- **`.git/config` read-only.** It was already a read-only bind in the agent container (verified), so the agent
  cannot set `core.hooksPath` to redirect away from the read-only `.git/hooks`. It is now also covered at the
  gate, so a spawned container cannot write it either. The session notes said `.git/hooks` and `.git/config`
  are read-only; they now also say this holds for containers the agent starts, and that `core.hooksPath`
  cannot be redirected.
- **masked_paths (the project repo's spec) is not implemented here.** The request was the gate-enforced cover
  check; the covers that exist today (secret masks, git, compose, lockdown) are what the gate now enforces for
  spawned containers. A general per-project `masked_paths` setting would add its paths to the same `covered`
  list and needs no further gate work.
- **Tests.** `tests/integration/test_step6_covers.py` is the spec's §5.2 bypass test, run from a gate-spawned
  container (a must-pass): binding the root, `secrets/`, `.env`, `.git`, `.git/config`, `.git/hooks`, a
  relative and a `..` spelling are all refused and never expose a seeded sentinel; a non-covered sub-directory
  binds; the Docker-API `Binds` form is refused too; `.git/config` is read-only. Unit tests:
  `test_review_step5.Covers` (overlap, compat, after-start swap) and `test_session.CoveredPaths`.
- **Tests that only covered the agent container (so missed this):** the selftest filesystem checks run by the
  probe inside the agent container — `test_step1_core.test_selftest_python_preset` / `test_selftest_lockdown`
  (the `.git/hooks`, `masked`, `.env shows .env.dev` cases) and `test_agent_can_commit`; the OMP lockdown
  cover tests `test_omp.test_lockdown_covers_repo_code` and `test_review_1001` (argv / in-container only); and
  the unit mount tests `test_mounts` (plan only). They stay — the in-session check is still worth having — but
  the gate test above is what guarantees the covers hold for spawned containers.

**This reopens the mount parts of the step-5 review; that area is re-reviewed (`docs/reviews/2026-10-01-step-5-coverage.md`, 5 Oct note) before the first real project runs.**

**Corrections after the independent audit (`docs/reviews/2026-10-05-covers.md`, same day).** The entry above over-claimed. Three highs were real and are fixed:
- **H1, a cover's parent renamed (confirmed on this kernel):** Linux refuses to rename a mount point but not a directory that contains one, so `mv .git .g` or `mv dev dev2` moved a cover to a path the gate's list did not name. Fix: in a dev-tier session, every directory between a grant root and a cover is bound onto itself in the agent's container (pinned), so renaming or removing it fails with EBUSY. Consequence: moving a file out of such a directory fails with EXDEV (`git mv` included; `mv` falls back to copy and delete, which copies the masked view). The session notes say so. Backstop: the gate records each cover's (st_dev, st_ino) at session start, never resolves a cover path again (a symlink left at the old name cannot redirect the entry), and refuses every further bind if a cover was moved, replaced or deleted. A future `masked_paths` setting needs no gate work beyond adding its paths to the covered list (the pins are derived from it) — the earlier "no further gate work" was only true with the pins.
- **H2, a sub-path swapped onto a cover between create and start:** the old after-start check ran after the entrypoint, and skipped a container that had already exited. Fix: start, restart and pod start now have the gate stop (for restart) and `init` each container and its dependencies, read `/proc/<pid>/mountinfo` while the entrypoint has not run (checked on this host: init gives a PID with mounts in place; an exited container can be re-initialised), and only then forward start. A missing PID or unreadable mount table is a refusal. A restart is forwarded as a start of the re-initialised container.
- **H3, a read-only grant bound read-write:** the gate keeps the read-only grant roots, forces `ro` on binds and grant-volume mounts from them (libpod and compat forms), and the mount check refuses a read-only grant mounted `rw`.
- **Builds (Tim's question):** a build context is not a bind. The client packs it inside the agent's own mount namespace, where every mask reads as empty, so `COPY secrets/` or `COPY .env` gets empty files and the dev-swap `.env` gets the `.env.dev` values; `COPY --from` is images only; `RUN --mount` binds the uploaded copy, not the project. Measured: a Containerfile COPYing `secrets/` and `.env` got 0 bytes of each. The gate now also checks the spooled context: content at a masked path means the context was not packed through the masks, and the build is refused. Not refused: a context that merely *contains* a cover as the session sees it (empty masks, `.git`), since that is what `COPY . /app` from a project root sends in every repo with a `.env` or `.git`, and refusing it would break those builds without protecting anything. (Tim asked for "a build COPYing a cover is refused"; this is narrower — say if you want empty covers refused too.)
- **Medium/low:** the `.git/config` probe that proved nothing was replaced with the rename cases (M1); added cases for the dev-swap `.env`, a nested mask, compose covers, and a read-only grant. A masked file with other hard links is reported when the session is planned (L1; a cover hides a path, not an inode). Naming the gate's grant volume directly is refused (L2, test). Image save and export are refused in the gate itself (L3). Not changed: `.git/config.worktree` (covered by the same code as `config`, not tested separately); lockdown covers (lockdown has no podman tier, so nothing can be spawned); `RUN --mount=type=cache` (per-session TMPDIR already, 2 Oct).

## 2026-10-06 · Track 1 (the grant is the primary wall) and the second covers audit (Tim)

The first covers fix was reviewed again (`docs/reviews/2026-10-06-covers2.md`, N1 confirmed). Covers can't be the primary guarantee, so there are two tracks.

**Track 1 — an enforced clean grant (`agentbox/grantcheck.py`), the primary rule; covers are defence in depth behind it.** Before a session starts (`ab run`) and at `ab project add`, each read-write grant root is scanned (masked and `mask_skip` sub-dirs skipped) for things that do not belong in a grant the agent gets read-write:
- a non-empty `.env` / `.env.*` / `*.pem` / `*.key`, or any file under a `secrets/` directory, that the masks do not cover;
- a `.git` with credentials in a remote URL (`scheme://user:pass@host`);
- live data: `*.db`/`*.sqlite`/`*.sqlite3`/`*.duckdb` over 1 MB, or any host path a compose file in the grant binds as a volume.
If any are found, the session refuses to start and names them. `ab project add --i-understand-grant-exposure`, or `ab project accept-grant-exposure <name>`, records an acknowledgement (a fingerprint of the findings, so a new exposure re-prompts), like history secrets. A path agentbox already masks or swaps is not flagged (the secret-file half of the check usually passes for a normal project; the live-data half is what catches cases like a database inside the repo). Documented as the primary rule in CLAUDE.md and the design doc: the grant holds code; secrets and live data live outside it.

**Track 2 — the N-findings, order N1, N2, N3, then the lows.** The two podman-behaviour checks the reviewer named were run first:
- **stop after init:** `podman create && podman init && podman stop` leaves the container `exited` with no PID. So N1 is real: a stop between the gate's check and the forwarded start lets the start re-initialise it and re-resolve a sub-path.
- **duplicate destination:** `--mount type=tmpfs,dst=/x --mount type=bind,...,dst=/x` is refused by podman (`duplicate mount destination`), either order. So N2 (a real bind mounted over a directory mask) would have failed the whole session, not silently exposed — but it is fixed to not produce the duplicate at all.

Fixes:
- **N1 (high):** the gate keeps a per-container lock. A start holds its containers' (and their dependencies') locks from `prepare_start`'s init-and-check through podman's start reply; `stop`, `kill`, `pause`, `unpause`, `restart`, `init` and `remove` for a container (and a pod's members) take the same lock, so nothing re-initialises it in the window. After the reply, with the locks still held, the gate rechecks: a different PID means a re-init slipped in (removed, refused); the same PID still running is re-checked strictly; an exited container is accepted because the held lock rules out a re-init. Unit tests plus a 150-iteration stop/start race itest (`test_step6_covers`, no leak).
- **N2 (medium):** nothing is mounted, pinned or listed inside a directory mask. The plan drops every mount whose destination is strictly under a mask/tmpfs cover; `pin_args` and `covered_paths` skip paths under a cover. So a git dir or compose file under `secrets/` no longer gets a real bind over the empty mask.
- **N3 (medium):** the gate checks `RUN --mount` itself, not only buildah: a `source=` that is absolute or climbs with `..` (for a context bind or a cache), and `bind-propagation=`/`relabel=`, are refused.
- **N4 (low):** another hard link to a covered file is masked too (not just noted), for masks, files under a mask dir, the real file behind the `.env` swap, and `.git/config`.
- **N5 (low):** `covers_intact` is checked at start as well as create; the message says a host-side edit (`git config`, an editor that saves by renaming) can trip it.
- **N6 (low):** a bind's source is walked for secret-named files that appeared after the session started; a non-empty, uncovered one refuses the bind (give-up limit 200k entries).
- **N7 (low):** a sub-path bind whose source is on a different filesystem from its grant root is refused with a clear reason (grant volumes are non-recursive binds).
- **N8 (low):** left as a documented heuristic, as the reviewer allowed. A name-based backstop (refuse any non-empty secret-named member) was tried and reverted: the dev-swap `.env` is non-empty by design, so it broke ordinary `COPY . /app` builds. The agent cannot get a cover's real content into a context anyway (masks read empty in the session), and the context-match check still refuses content at a truly-masked path.
- **N9 (test):** a symlink created at runtime inside a bound directory, absolute or relative, cannot reach a cover (tested).

**Doc over-claims the audit listed, corrected:** the H2 response, the `prepare_start` docstring and the test header no longer say a swap "never reaches a running process" without the N1 lock; the "masked_paths needs no gate work" note is corrected (entries missing at start can't be pinned; a masked dir holding a git/compose file is the N2 shape); the hard-link line now reflects N4 (masked, not just noted); the build note reflects N3/N8; the 2 Oct "dependencies without a separate start check" note is updated.

**Real projects stay off until Track 1 has landed (it has) and N1/N2/N3 are fixed (they are) and this area is independently re-reviewed again.**

## 2026-10-06 · Threat model set, and the fifth review scoped (Tim)

The threat model is now written at the top of `docs/design.md`: agentbox targets **mistake containment and cross-project isolation**, and is explicitly **not** a defence against a deliberately malicious or prompt-injected agent. The primary secret/data control is operational — keep secrets and irreplaceable data out of the grant — with `grantcheck` as its safety net, not an exhaustive wall. With that decided, from the fifth review (`docs/reviews/2026-10-06-final.md`) only four items were acted on; the rest are recorded below as known limitations, not TODOs.

**Done:**
- **H3 — `mask_skip` is not an exemption.** `grantcheck` no longer skips `mask_skip` folders: it scans them and reports a secret-named file there as "unmasked (mask_skip)" (the mask also skips it, so it would be exposed). The refusal message no longer offers `mask_skip` as a remedy. Design doc updated. (`grantcheck.scan`, `test_grantcheck.test_mask_skip_is_not_an_exemption`.)
- **M4 — the ack shows the findings and tracks content.** The exposure fingerprint is now over each finding's content signature (path + size + mtime + inode), so a file whose content changes re-prompts, not only a renamed one. `ab project add --i-understand-grant-exposure` and `ab project accept-grant-exposure` both print the full findings list (not a bare count). (`grantcheck.fingerprint`, `_sig`; `test_grantcheck.test_fingerprint_changes_with_content_not_just_path`.)
- **Cheap half of H1.** The gate refuses the `U` / `chown` mount options on grant binds and grant-volume SubPaths (libpod `mounts`/`volumes` and compat `Binds`/`Mounts`): an accidental recursive re-own of bound project files is a mistake-model harm. `grantcheck` reports a grant directory or file it cannot read, or that another user owns, as a **warning** ("a container's data dir? move it out of the grant"); the warning is shown and does not descend into the directory, but does not by itself block the session. (`gate.VOLUME_OPTS`/`MOUNT_OPTION_OK`; `test_review_step5.test_u_and_chown_mount_options_refused_on_grant_binds`; `test_grantcheck.test_warns_on_foreign_owned_or_unreadable_entries`.)
- **Backups include everything on disk.** Confirmed: the per-session backup is an rsync of the grant tree, not a git export, so untracked and gitignored files are kept (only the cache dirs in `EXCLUDE_NAMES` and `mask_skip` folders are left out). Restore is the mistake-model safety net. (`test_backup_tokens.test_untracked_and_gitignored_files_are_backed_up`.)

**Known limitations (accepted under the threat model, not TODOs).** These are places where a *deliberately* hidden secret or an unusual data shape gets past `grantcheck` and the masks. They matter for a malicious agent, which is a non-goal; the operational rule (keep secrets and live data out of the grant) is the real control.
- **H2 / M1–M3 — `grantcheck` catches shapes, not everything.**
  - **Secrets under other names** (review shapes 4, 5, 16): a credential in `config/prod.yaml`, `deploy/id_ed25519`, `terraform.tfstate`, `.npmrc`, `.git-credentials`, a kubeconfig, a token-only git URL (`https://TOKEN@host`), `http.extraheader`, or a submodule's `.git/config` is neither masked nor flagged. The check keys on the mask's four name patterns plus `user:pass@` git URLs; it does not scan file contents.
  - **Data shapes beyond the suffix/size list** (shapes 8–13): a sqlite file under 1 MB, a `-wal`/`-journal`, a `.sql`/`.dump`/`.rdb`/`.aof` export, a Postgres/MySQL/Mongo/Redis data dir with no `.db` file in it, or a data dir bound by something other than a recognised compose file (a quadlet, a `podman run -v` in a script). Detection is by name/suffix and by compose binds that contain a `.db`-type file, not by database magic bytes or by "untracked = data".
  - **`data_ro` grants are not scanned by `grantcheck`** (shapes 2, 22). `history_secrets` does scan them for committed secret names; live data there is the grant's declared purpose.
  - **Exempt names and skipped dirs** (shapes 6–7): real values in `.env.dev`/`.env.example`, or a secret under `.venv`/`node_modules`.
  - **Files written into a grant during a session by a host process** (shape 21): the scan runs at start; the masks are fixed then. The operational rule is that no live service writes into a grant.
  - ~~**The expensive half of H1:** the gate does not refuse a bind of a foreign-owned dir at bind time.~~ **Done 6 Oct** (see the `ab init` / session-guard entry below): the gate now refuses a gate-spawned container's bind whose source is owned by another uid (`_refuse_if_foreign`), and `grantcheck` still warns at scan time. A missing source is left to podman to reject.
- **The L-series (lows) from the review:** `--with-secrets` on repo-local secrets is refused with the real requirement (not the dead-end `accept-grant-exposure`, fixed 14 Oct); a growing DB re-prompts as it crosses each MB; symlinks across grants; a grant symlink retargeted by a host process between scan and mount. All fail closed or are host-process-only. (Four items; earlier drafts miscounted this as "L1–L6".)

## 2026-10-06 · `ab init` scaffolds the safe layout; data in a named volume, `--data-bind` deferred (Tim)

`ab init <pod|python> --name <n>` makes the only project shape that passes `grantcheck` with no override — the safe layout is the one thing it can produce, rather than something to assemble by hand and get right. It writes the tree (`.gitignore`, a 0600 gitignored `.env`, the committed fake twin `.env.dev` with the same keys, `AGENTS.md` stating the enforced reality, `README.md`, an `app/`+`tests/` skeleton, `dev/fixtures/`; the `pod` template adds `compose.yaml`, `compose.dev.yaml`, `Containerfile`), `git init`s a normal working repo with a first commit, optionally adds and pushes `--upstream`, and then runs `ab project add` itself so the project is registered and grant-checked immediately. `agentbox/initproj.py`; `tests/unit/test_init.py`'s `test_fresh_project_is_clean_by_construction` asserts the load-bearing property for both templates: zero grantcheck findings, zero warnings, zero overrides. `repos_dir` (default `~/repos`, `AB_REPOS_DIR`) was added to config so this is testable.

**Live data lives in a podman named volume (`<n>_data`), not a `./data` bind.** The bytes sit outside the repo tree, so a repo-level `rm` or `git clean` cannot take them, and no agent session is ever granted the volume (the gate refuses any named volume the session did not create). This is the durable default and needs no masking. In-pod `/data` is identical dev and prod (the dev stack binds `./dev/data` there, the live stack the volume), so the app code never branches on environment for its data path.

**The `python` template takes its data path from config, not a `./data` in the tree** (Tim, 6 Oct). There is no live stack, so instead of a volume the app reads `DATA_DIR` from the environment: `.env.dev` (what the agent sees) sets `DATA_DIR=./dev/data` (fake data in the repo), while the real path lives only in the masked `.env` and is used outside the sandbox. No `./data`, no `dev/data`→`data` overlay. The substitute mechanism stays `.env`-only for now; the `dev/data`→`data` overlay is not built unless a real project forces it.

**The per-session rsync snapshot is NOT a data backup, and `ab init` must never present it as one** (Tim, 6 Oct). It is same-disk (`~/.local/share/agentbox/backups/...` on the same LVM), and only as fresh as the last session *start*, so for production data that changes between sessions it is neither off-box nor current. It exists to undo a mistake *within* a session (restore the grant to how it was at start), nothing more. So `ab init` was explicitly **not** built to register `./data` with the per-session backup as if that made it safe (option 2 in the scoping question, rejected). The upstream backs up code only; `.env` is gitignored; the data volume is the user's to snapshot — `ab init` says so in its output.

**`--data-bind` is deferred, with a fixed contract for when it lands:** live data in a gitignored `./data` inside the repo, masked in sessions by the existing cover mechanism (a tmpfs cover over `./data`, enforced at the gate like `secrets/`, and `grantcheck`-aware so an uncovered `./data` still blocks). It will require the user to name their OWN external backup target (`--data-backup <target>`); agentbox masks `./data` but explicitly does **not** back it up, and `init` prints that `./data` is the user's to back up. No new backup subsystem is introduced for it. Until then, use the named-volume default.

## 2026-10-06 · Fifth-review H-series confirmed, and the forgotten-session guards (Tim)

The three fifth-review items that pivoted to the threat model / `ab init` before they were confirmed are now landed with tests under the mistake-containment model:
- **H3** (`mask_skip` is not an exemption): `test_grantcheck.test_mask_skip_is_not_an_exemption` — a secret-named file and a >1 MB db under a `mask_skip` dir both still produce findings, and the refusal message offers no `mask_skip` remedy.
- **M4** (the ack shows findings and tracks content): `test_session.test_a_content_change_reprompts_not_just_a_path_change` (accept, rewrite the same file's bytes, session refuses until re-acked) and `test_session.test_accept_shows_the_full_findings_not_a_count` (the CLI prints every finding).
- **H1**: the cheap half (gate refuses `U`/`chown` on grant binds and SubPaths) was already tested; the **expensive half is now built** — the gate refuses a gate-spawned container's bind of a foreign-uid source (`gate._refuse_if_foreign`, `test_review_step5.test_a_bind_of_a_foreign_uid_dir_is_refused`), and `grantcheck` still warns at scan time (`test_grantcheck.test_warns_on_foreign_owned_or_unreadable_entries`). The H2 / M1–M3 secret-name and DB-shape tail stays a documented known limitation; not built.

**Forgotten-session guards** (a session ran ~30 h holding eight containers before it was noticed). Chosen for least surprise, no auto-reaping:
- `ab ls` now shows each session's **start time, age and idle time**, and flags a running session idle longer than `session_idle_warn_hours` (default 6) with `<-- idle` plus a warning line telling how to end it. Idle is measured as time since the agent last wrote to its state dir (transcripts/memory/settings) — a cheap proxy (`session.idle_seconds`), `?` when it can't be told.
- `ab run` **warns** (does not block) when a session for the same project is already running, naming it, so a second session is never started unawares.
- **Auto-reaping was rejected**: tearing down a long-running session that is actually working would be destructive and surprising. The run-collision warning plus the `ab ls` flag mean a session cannot sit for a day unnoticed once you touch the tool again, without the launcher ever killing live work. `ab gc` still only reaps sessions whose launcher is gone (unchanged).

**Minor CLI** (cosmetic): `ab project rm` takes several names (all-or-nothing: a bad name removes none); `ab run` accepts positional `ab run <agent> <project>` as well as the `--agent`/`--project` flags (the flag form keeps `--shell` and `-- <extra>` passthrough; in the positional shorthand, flags still go through the flag form or after `--`).

## 2026-10-06 · Cleanup audit, safe-now pass: comments, real enforcement tests, support dead code (Tim)

Acting on `docs/reviews/2026-10-06-cleanup.md`, safe-now items only; no enforcement behaviour changed, no enforcement code removed (that is deferred until the tests around it bite — see the report's follow-up).

**Measured coverage** (`.venv`, `coverage run --branch`, unit tests; itest excluded): TOTAL 79%→80%; `hardening.py` 94→99%, `grantcheck.py` 84→88%, `gate.py` 79→80%, `session.py` 82%, `sockguard.py` 57% (the remainder is itest-only).

**Comments/docstrings (Rank 2):** 13 wrong comments corrected to the audit's "correct statement" (no behaviour change).

**Real enforcement tests (Rank 1/1b), each mutation-proven — guard disabled → test red → restored → green:**
- E2 `gate.holder_ns` (both fakes override it): PID-reuse check (PID must be in the holder's own cgroup) — `test_gate.HolderNs.test_refuses_a_reused_pid_not_in_the_holders_cgroup`, disabling `cid not in cgroup` → red; plus the not-running and wrong-label branches.
- E3/T2 swap-at-start on the LIVE path: the two tests that called the dead `after_start` now drive `prepare_start` — `test_review_step5.Starts.test_what_was_mounted_is_checked_at_start` / `test_grant_volume_mount_checked_at_start`; disabling `prepare_start`'s `mount_violations(strict=True)` → red (5 failures).
- E4 `after_start_checked` PID recheck — `Starts.test_after_start_checked_refuses_a_reinitialised_pid`; disabling `if now and now != pid` → red.
- E7 `gate.unmasked_secret_under` (new secret file, secrets/ dir file, scan-limit) — `CoversAudit.test_unmasked_secret_under_finds_late_secrets`; `return p`→`continue` → red.
- E8 `covers_intact` deleted cover — `CoversAudit.test_covers_intact_detects_a_deleted_cover`; `except OSError: return c`→`continue` → red.
- E1/T1 `hardening._audit_mount` bind-source/type/propagation with an allowed destination — `test_hardening.HardeningTest.test_mount_source_type_and_propagation_refused_with_an_allowed_destination`; disabling the source-outside check → red.
- E13 `session._check_setup` (adapter mount/tmpfs outside root, cover outside project, bad env, comma) — `test_session.CheckSetup.*`; disabling the mount-root check → red.
- E14 foreign/unreadable file warning, E15 uncovered secrets/ file, E16 `config.worktree` creds + compose long-form/`$VAR`/single-file/covered — `test_grantcheck.GrantScan.*`; each guard disabled → red.
- E17 `sockguard.config` bad mode and unsafe project name — `test_sockguard.Config.test_config_refuses_a_bad_mode_or_unsafe_project_name`; disabling either guard → red.
- T4 production config (both fakes force `infra_pods`/`compat_creates` on): `test_review_step5.ProductionConfig` refuses Docker-API creates and infra pods with production's own config; disabling `compat_creates` guard → red.
- T3 the misnamed `test_after_start_rejects_a_swap_onto_a_cover` renamed to `test_mount_violations_rejects_a_grant_volume_swapped_onto_a_cover` (it calls `mount_violations`, not `after_start`).
- T8 the mid-file `unittest.main()` in `test_gate.py` and `test_hardening.py` moved to the end, so the classes after them (`NoProxy`, `SpellingAndVerification`, `MaskFile`) run under direct execution too.

**Support dead code removed (Rank 3, SUPPORT modules only):** duplicate imports and the always-`?` name in `cli._mask_dsts`; two function-level `import subprocess` in `session.py`; the unused `project_root` param of `Adapter.seed_state` (base + Claude + caller); `getattr(sess, "podman_dev", …)` → `sess.podman_dev`; unused `reg_root` in a test.

**Deferred (recorded, not done):** all ENFORCEMENT dead code (D-E1..D-E11) and the duplicated enforcement logic (three secret-name checks, five "covered" computations, three `mask_skip` resolutions) — consolidate later, with tests. The `caps` preset key stays (documented inert; removing it breaks custom TOML). The "secrets.env created mid-session" drift is the accepted host-writes-during-session known limitation and was not expanded.

## 2026-10-07 · Session commands grouped under `ab session` (Tim)

The session-management verbs — `ls`, `kill`, `gc`, `preview` — moved from the top level to a noun namespace, `ab session ls` / `kill` / `gc` / `preview`, mirroring `ab project` and `ab keys`. `ab run`, `ab init` and `ab selftest` stay top-level: `run`/`init` are the hot-path verbs that *create* a project or session, and `selftest` is keyed by `--project` (it spins up a throwaway session to check a project's boundaries), not an existing session. Clean cutover, no top-level aliases — the launcher is pre-release, so there is no installed base to keep compatible; aliases are easy to add later if wanted.

Why: `ab ls` listed *sessions* while `ab project ls` listed *projects*, so bare `ab ls` was ambiguous. Now there are two parallel namespaces — **`ab project`** for the durable registry entries (the configuration: a root grant, preset, data grants, egress) and **`ab session`** for the live instances (list, kill, gc, preview) — and one project can have many sessions over time. Help text, printed warnings (idle/collision), the design-doc Usage table and inline references, trial.md, RUNTIME.md, progress.md, and the tests were all updated; older dated entries above that say `ab ls`/`ab kill`/`ab gc`/`ab preview` mean the `ab session …` forms now. `make test`: 494 OK.

## 2026-10-14 · `--with-secrets` dead-end fixed; the keyed-pod secret model confirmed (Tim)

**Bug (fixed, message only).** On a scaffolded pod (real `.env` in the repo root, masked by default),
`ab run --with-secrets` turned the masks off, so Track 1 (`grantcheck`) saw an uncovered `.env` and refused —
pointing at `ab project accept-grant-exposure`. But that command evaluates the project's *masked default*
config (`_mask_dsts`), where `.env` is covered, so it reported "nothing to accept": a remedy that does
nothing, and `--i-understand-grant-exposure` is an `ab project add` flag, not a `run` flag. The refusal under
`--with-secrets` now states the real requirement instead of the dead-end command (`session._prepare_reserved`;
`test_session.GrantExposure.test_with_secrets_message_states_the_real_requirement`). No change to *whether* it
refuses — only the guidance.

**Design, confirmed from the code (no behaviour change).** `--with-secrets` sets `secrets=exposed`, which
`mounts.plan` reads as "apply no masks", giving the agent read-write to the real secret files in the grant.
That is in tension with Track 1 and is **only cleanly usable for a project whose real secrets live OUTSIDE the
grant** (nothing in the grant matches the mask names); for repo-local secrets it is refused by design (a grant
is for code). The sanctioned ways a real external key reaches runtime without the agent getting read-write to
it inside the grant:

- **A key the agent itself needs** (e.g. a third-party API the agent calls during development): `ab keys
  set <provider>` → `~/.config/agentbox/keys/<provider>` (0600). That path is under `config_dir`, a protected
  path no grant may overlap (`paths.protected_extra`), so it is never in the grant. It is mounted read-only
  and exported as `AB_KEY_<PROVIDER>` just before the agent starts; the provider's API domain is allowlisted
  in egress. The agent can *read* the value (env) but never has read-write to the key file.
- **A pod's own runtime secret** (the live stack's external API key, e.g. a third-party API it calls): lives
  in the real `.env`, which is **host-only** and used at **deploy** (`ab deploy`, planned) when the live stack
  runs on the host. In a session the pod uses `.env.dev` (low-value dev creds) via the dev-swap; the real
  `.env` is never mounted into a session. So the keyed pod develops against dev creds and only ever uses the
  real key outside any session.

Net: the agent never needs — and is never given — read-write to a real external key inside the grant.
`--with-secrets` remains a narrow escape hatch for the secrets-outside-the-grant case, not the keyed-pod path;
whether to keep it at all, given Track 1, is left open for a later pass.

## 2026-10-15 · Lockdown OMP keeps `--no-extensions` (plugins off in lockdown)

- **What:** the `lockdown` preset continues to launch OMP with `--no-extensions` (plus `--approval-mode=always-ask` and the lockdown overlay), as it already does (`adapters/omp.py` `approvals_on_args`). This disables OMP's extension discovery entirely — the repo's `.omp/`/`.claude` code *and* the user's own `~/.omp` plugins.
- **Considered:** dropping `--no-extensions` so the user's plugins load in lockdown, relying on the REPO_CODE covers alone (empty, read-only mounts over repo-shipped `.omp/`, `.claude/extensions|hooks|tools`, settings and MCP) to keep repo code from running. The covers were shown to neutralise repo code even with extensions on (itest, 1 Oct), so they — not `--no-extensions` — are the real enforcement.
- **Why keep it:** lockdown is the "review-only, nothing runs unasked" profile; `--no-extensions` matches that intent and keeps the covers as defense-in-depth rather than the sole wall. The cost (the user's own plugins are off in lockdown) is small and bounded to lockdown — other presets run with extensions on — and one of the user's plugins (`@narumitw/pi-statusline`) is broken upstream regardless (seen in `make omp-live`, 15 Oct).
- **To revisit:** if lockdown review sessions come to depend on the user's plugins, drop `--no-extensions` and lean on the covers; it is a one-line change in `approvals_on_args`.

## 2026-10-15 · Dev databases use a session-created named volume, not a host bind (audit #7)

- **What:** the gate refuses binding a host path owned by another uid into a spawned container (the H1 fix, `gate.py` `_refuse_if_foreign`). A dev database in a `compose.dev.yaml` that binds a host directory takes ownership of that directory on first `up`, so the next `up` after a `down` is refused. We keep the strict check unchanged and steer dev databases to a **named volume created in the session**, which the gate already allows (it refuses only named volumes the session did not create).
- **Why:** the check is exactly the accident-containment the audit asked for (a session must not reach a live stack's data dir). Loosening it with a per-project exempt-paths list would reopen that hole for the listed paths. The pod scaffold already puts live data in a named volume; dev stacks should do the same.
- **Guidance:** in `compose.dev.yaml`, give a database service a named volume (e.g. `pgdata:/var/lib/postgresql/data` with a top-level `volumes: { pgdata: {} }`), not `./dev/data/db:/var/lib/postgresql/data`. A restart of a stopped container is unaffected; only a fresh `up` over a host-bind data dir the container chowned is refused. Documented in design.md.

## 2026-10-15 · Backups exclude the covered git/compose files; restore without --delete (audit #8)

- **What:** the pre-session backup excludes exactly the gate's covered paths (`1927027`): `.git/config`, `.git/hooks` and the compose files, alongside the secret masks. We keep this. `.git/config` can hold credentials, and the agent cannot damage any of these (they are read-only in the session), so there is no reason to copy them into a snapshot on disk.
- **How to restore:** copy a snapshot from `~/.local/share/agentbox/backups/<project>/<timestamp>-<session>/` over the project **without** `rsync --delete` (e.g. `rsync -a <snapshot>/<grant>/ <project>/`), so the excluded, still-present covered files (`.git/config`, hooks, compose, real `.env`) are preserved rather than removed. Documented in design.md.

## 2026-10-16 · `--with-secrets` dropped; masks can no longer be turned off (Tim)

- **What:** the `ab run --with-secrets` flag is removed, along with its plumbing (the `with_secrets` path in `presets.effective` that set the secrets value to *exposed*, `session.load_project`/`Session`/`_prepare_reserved`, and `mounts.plan`'s `secrets` parameter). `ALLOWED` lists only `locked` and `masked` for the secrets setting, so the *exposed* value was reachable *only* through this flag; with it gone, secret masks always apply and there is no route to turn them off. The secrets project setting remains as displayed metadata (locked/masked) but no longer gates masking.
- **Why:** reviewing the open question from 14 Oct, `--with-secrets` had no valid effective use. In its one "allowed" case (real secrets *outside* the grant) nothing in the grant matches the mask names, so turning masks off did nothing; in every case where it *would* act (secrets in the grant) Track 1 refused it; and a secret in a `data_ro` grant would have been exposed **unguarded**, since `grantcheck.scan` covers only `root + data_rw`. So it could never both run and be safe. The sanctioned paths cover the real needs: a key the agent itself needs via `ab keys set <provider>` (outside every grant, read-only, `AB_KEY_<PROVIDER>`), and a pod's own runtime secret via the real `.env` at deploy. Supersedes the "left open" note of 14 Oct.
- **Tests/docs:** removed `test_policy.test_with_secrets` (+ the lockdown-refusal assertion), `test_mounts.test_with_secrets_exposes`, `test_session.…with_secrets_message…`; `make test` (505) green, `make itest` re-run to confirm the launcher still stands up a session. design.md, USAGE.md (regenerated), TRIAL.md, progress.md updated.

## 2026-10-26 · The preset redesign, `ab project set`, and the open-egress invariant (Tim)

`ab init` is now the one place a project is fully configured, and a registered project can be changed in
place. The work landed in steps; an audit of the half-built state produced ten findings (F1-F10), all
actioned here.

**One definition of the project-setting flags.** `--preset`, `--data-ro`, `--data-rw`, `--egress`,
`--extra-domain`, `--build-memory`, `--mask-skip`, `--podman`, `--compose-project`, `--dev-image`,
`--observe-logs`/`--no-observe-logs`, `--accept-history-secrets` and `--i-understand-grant-exposure` are
declared once (`cli._add_project_setting_args`) and applied once (`cli._apply_project_settings`), for
`ab init`, `ab project add` and `ab project set` alike, so the three cannot drift. `test_policy.SharedArgsTest`
compares the three parsers' actions; `test_init.SharedArgsParityTest` compares the registry entry the same
flags produce through init and through add. `ab init` therefore configures a project completely at creation
time (it used to hand `cmd_project_add` a hardcoded all-defaults namespace), and prints the effective
configuration with each value's source, as add and set do.

**The preset set.** `build` (was `pods`), `build-open`, `script` (was `python`), `research`, `operate`,
`analysis-offline`, and `lockdown` unchanged. `pods`/`python` are kept as **true aliases**: separate BUILTIN
entries holding the identical dict, not a redirect, so an existing registry entry resolves exactly as before,
provenance string included (`test_pods_and_python_resolve_identically_before_and_after`). `ab init pod`
defaults to `build`, `ab init python` to `script`.

| | lockdown | build (=pods) | build-open | script (=python) | research | operate | analysis-offline |
| --- | --- | --- | --- | --- | --- | --- | --- |
| compose | ro | rw | rw | ro | ro | ro | ro |
| egress | locked | packages | **open** | packages | **open** | packages | locked |
| podman | none | dev + live observe | dev + live observe | none | none | **live observe only** | none |
| caps | refused | opt-in | opt-in | refused | refused | refused | refused |
| approvals | on | off | off | off | off | off | off |
| data | ro-only | declared | declared | declared | declared | ro-only | ro-only |

`operate`'s `{tier = "none", live = "observe"}` needed no new code: `session.podman_access` already keys on
tier **or** live. The `secrets` value is vestigial metadata (16 Oct: masks can no longer be turned off).

**The open-egress invariant (F8b), stated exactly.** `egress = "open"` is an attribute of the preset
*definition* (research and build-open declare it). It is never granted by live reference: `effective()`
demotes a preset-sourced `open` to `packages`, so the only thing that actually opens a project is an `egress`
key on its own registry entry. `materialize_open_egress()` writes that key when a project is registered or
edited with such a preset, so `ab project show` prints it as project-sourced and `projects.toml` shows it.
Three consequences, all deliberate:
- editing a preset file to say `open` later does **not** open any already-registered project;
- a **hand-written** registry entry with `preset = "research"` and no `egress` key resolves to `packages`
  (fail-closed), not open — `test_an_open_preset_is_fail_closed_by_live_reference`;
- because the open default lives on the definition rather than in a name list, a user's own `research.toml`
  that says `egress = "locked"` stays locked. (The first draft used a `DEFAULT_OPEN_PRESETS` name list, which
  a user file could not override. That list is gone.)

**F2 — changing a preset clears the overrides it was set against.** A project switched from `research` to
`analysis-offline` kept `egress = "open"`, so "offline" was open. Changing the preset (via `set`, or `add`
where there is nothing to clear) now drops the stored **security** overrides — `egress`, `podman`, `data_ro`,
`data_rw`, `extra_domains`, `observe_logs` — applies the new preset including its open-egress attribute, and
prints what it cleared. Overrides given in the same command are kept. `build_memory`, `compose_project`,
`mask_skip` and `swap` are not posture and survive.

**F8a — a user preset under a new name inherits lockdown's values** for every key it omits (it inherited
`python`'s, so a one-line file quietly got packages egress and approvals off). A file named after a built-in
still customises that built-in.

**F1 — the lockdown ceiling now covers `podman.live` and `observe_logs`.** It checked `podman.tier` only, so
`lockdown` + `live = "observe"` handed a review-only project read access to the live stack; `observe_logs` is
not one of `presets.SETTINGS`, so the override loop never saw it.

**F7 — `exec` (tier or live) is refused at validation**, so `ab project add/init/set --podman exec` is
refused where it is written, not at the next `ab run`. The value stays known, so the message is "not built"
rather than "bad value"; `session.podman_access` keeps its own check behind it.

**F3 — no registry edit while a session for the project is live.** `ab project rm` used to succeed and orphan
the session: the entry vanished, `ab project show` denied the project existed, the containers kept running,
and the grant lost its overlap protection, so another project could be registered over the live grant. `rm`
(all-or-nothing across names), `accept-grant-exposure`, `accept-history-secrets` and `reset-state` now refuse,
naming the session and the `ab session kill <session>` that ends it. **No `--force`**: ending live work is
`ab session kill`'s job, consistent with rejecting auto-reaping (6 Oct), and with the `ab project` /
`ab session` namespace split (7 Oct).

**F5/F9 — `ab project set NAME [flags]`** changes a registered project in place, re-running everything `add`
validates (preset, ceiling, build_memory, grantcheck, history secrets, the root grant), so a `set` cannot
leave an entry a fresh `add` would have refused. `--unset KEY` returns a setting to its preset value;
`--clear-data-ro`/`--clear-data-rw`/`--clear-extra-domains`/`--clear-dev-images` empty a list setting; giving
`--unset KEY` and that key's own flag together is refused. `--unset egress` on an open preset deliberately
does not re-materialise open (otherwise it would be a no-op exactly where it matters); the fail-closed
resolution applies instead. **`root` is still not editable** — moving a code grant stays `rm` + `add`, since
it changes overlap, backups and orphaned state.

**F4 — read-only data grants are scanned, as warnings.** `data_ro` was not scanned at all (the M2 known
limitation), so whatever a read-only grant held was invisible. `grantcheck.scan(warn_grants=...)` now walks
them with the same checks and reports the findings as warnings at add, set and session start. They stay
**allowed**: a read-only grant full of live data is the declared purpose of `analysis-offline` and `operate`.

**F6 — `ab init` validates every setting before writing anything.** A bad flag used to scaffold the tree,
git-init it, commit, and only then fail at registration, leaving an unregistered directory that made the
corrected retry fail with "already exists; refusing to scaffold over it".

**F10 — `--preset` lists every preset that exists** (built-ins in table order, then user presets) with its
one-line description, in `--help` and in the unknown-preset error, and `choices` now refuses an unknown name
at parse time. `docs/gen_usage.py` generates `docs/USAGE.md` against an empty config dir so the reference
lists the built-ins only, whoever runs it.

## 2026-10-27 · Second preset/settings audit: one settings table, then F1-F11 (Tim)

The audit returned eleven findings, and named the pattern behind five of them: a setting key missing from one
of five hand-maintained parallel lists (`cli.SECURITY_OVERRIDES`, `cli.UNSETTABLE`, `registry.PROJECT_KEYS`,
the display gating in `_print_effective`, the ceiling's looseness orders). Same drift class as the five
duplicated "covered" computations in `docs/TODO.md`: when one property of a key lives in five places, adding
a key gets four of them right. So the lists went first, and several findings then fell out for free.

**One table (`agentbox/projectkeys.py`).** One row per registry key, answering every property of that key:
its CLI flag(s) and argparse dest, which validator checks it, its allowed values **tightest first** (which
*is* the ceiling's looseness order), whether it is security-relevant, whether a preset change clears it,
whether `--unset` takes it, how `ab project show` displays it, and when it is inert and why. `Key` has no
defaults on the decision fields, so a new key is a `TypeError` until each is answered, and `validate_entry`
refuses a key that is not in the table — a key cannot be added anywhere else. Derived from it:
`presets.SETTINGS`/`ALLOWED`/`LOOSENESS`/`EGRESS`/`PODMAN_TIERS`, `registry.PROJECT_KEYS`,
`cli.SETTING_FLAGS`/`SECURITY_OVERRIDES`/`UNSETTABLE`/`CLEAR_FLAGS`, the ceiling comparison, F7's
loosening labels and F8's inert markers. The small validators moved out of `session.py` into it, with no
aliases left behind.

**Deliberate consequences of the table, beyond the audit's list:**
- the clearing set is the `clears` column, so a hand-written preset-setting override (`approvals`,
  `compose`, ...) is cleared by a preset change too — an override must not outlive the preset it was set
  against, whichever key it is;
- `--clear-mask-skip` exists, falling out of "list-valued and unsettable";
- `secrets` is marked `(ignored: masks always apply and cannot be turned off)` rather than removed — there is
  nothing left for it to enforce (16 Oct), and the display now says so honestly; same treatment as `caps`.
  Removing both keys is a clean follow-up but breaks existing preset files, so not in this round.

**The findings.**
- **F1 — open egress is written only when a preset is NEWLY chosen.** `materialize_open_egress` ran on every
  edit, so `ab project set p1 --build-memory 4g` on a research project silently opened its egress. One
  `newly_chosen` flag (fresh entry, or a real switch per `same_preset`) now gates both the clearing and the
  write; re-choosing the same preset is not "newly chosen", so a hand-written entry with no `egress` key
  stays fail-closed at `packages`.
- **F2 — liveness is a running container's label.** `_refuse_if_live` read the project from `session.json`
  and required a live launcher PID, so a session whose launcher had died looked absent — exactly the case
  `ab session gc` leaves alone, and exactly when `rm` orphaned it. It now asks podman for any **running**
  container labelled `agentbox.project=<name>`, taking the project and the session name from the container's
  own labels. The tests drive the fake podman's `ps` output instead of mocking `sessions()`.
- **F3 — overlap covers every grant pair.** `check_grant`'s `other_roots` only ever held other projects'
  *roots*, so a `data_rw` grant could sit inside another project's `data_rw` or `data_ro`.
  `paths.check_overlaps` is now the one cross-project check and the rule is the matrix: a read-write grant
  may not overlap any grant of another project, in either direction; read-only may overlap read-only. Run at
  add, set and session start. `check_grant` keeps only "is this path safe in itself?", so there is one
  mechanism rather than two drifting ones.
- **F4 — `compose_project` and `dev_images` are security-relevant and cleared** (from the table), and an
  explicit `compose_project` is displayed together with the fact that it waives the live-stack ownership
  check.
- **F5 — the ceiling is a preset attribute**, `ceiling = true`, not `preset_name == "lockdown"`: true for
  lockdown, and true by default for any preset a user file defines *or modifies* unless it says
  `ceiling = false` (fail-closed, and consistent with a new user preset inheriting lockdown's values —
  customising `build.toml` makes that a ceiling too). The comparison is generic, through the table's
  looseness, so it covers `podman` component-wise and `observe_logs` with no per-key code.
  `lockdown.toml` is still refused.
- **F6 — a swap can no longer expose a secret.** The stand-in may not be a masked name and the destination
  must be one, so `swap = { "notes.txt" = ".env" }` — the real `.env` mounted at an unmasked path while the
  mask covered the original — is refused. This invalidates the design doc's old `secrets.env` example, which
  is replaced with `.env.local`.
- **F7 — a preset change reports before → after**, labelled from the looseness order:
  `egress: locked → open (loosened by the preset change)`, `observe_logs: true → false (tightened ...)`,
  `(cleared ...)` for an unordered key.
- **F8, F10 — from the table.** Every stored setting is shown, with `(ignored: ...)` when the posture makes
  it do nothing, instead of being hidden (which had hidden a waived ownership check, a dead allowlist, and
  `swap` and both acknowledgement keys from every project); `--unset` on a key the project never stored says
  so instead of claiming a change.
- **F9 — left as-is, benign.** Noted in `docs/TODO.md`.
- **F11 — the whole entry is validated before saving.** `set` checked only what the command touched, so a
  hand-written key or value survived the save and failed afterwards — a secret-exposing `swap` was *stored*,
  and only the closing effective-config display raised. `projectkeys.validate_entry` (unknown keys, every
  value through its own validator, root/preset present) now runs before any write and again at session start,
  so `load_project` is as strict as `set` and a failed `set` writes nothing. `projects.toml`'s header stops
  inviting hand edits and points at `ab project set`.

**Process (CLAUDE.md).** A rule was added after I reverted `tests/live/claude-live-pass.txt`, which held a
genuine `make claude-live` result Tim had not yet committed: uncommitted changes I did not make are his —
never revert, stage or commit them; report and ask. Baseline comparisons go in a separate worktree, never a
`git checkout` in the live tree.

**Added the same week (27 Oct).** Two follow-ups from reading the output on a real project:

- **`ab project check <name>`** (read-only). `grant_exposure_accepted` is a fingerprint — a hash of each
  finding's path, size, mtime and inode — so `ab project show` could only print an opaque number, and there
  was no way to see *what* had been accepted or whether it still described the grant. `check` runs the same
  scan a session runs and prints the findings in full, both fingerprints, and the verdict (accepted /
  changed since accepted / not accepted / stale acceptance / clean), exiting 1 when a session would refuse.
  It writes nothing, and unlike `rm`/`set`/`accept-*` it is **not** refused while a session is live: seeing
  what a running project accepted is exactly when you want it. `ab project show` points at it whenever an
  acknowledgement is stored, and `check` notes when an accepted exposure sits beside `egress = "open"`.
  What the fingerprint does and does not catch, measured: editing a flagged file (size or mtime) re-prompts,
  as does a new or removed finding; a change *inside* a flagged directory, or to the credential in a git
  remote URL, does not, because those findings are fingerprinted at directory/path granularity.
- **A provenance log beside the pass record.** `freshness.record` appends
  `<commit> <ISO timestamp> egress=<mode> host=<hostname>` to `tests/live/claude-live-pass.log`
  (append-only, committed with the record). The one-line record is overwritten by each run, so an overwrite
  left no trace; the log makes it visible after the fact, which is why a loud-overwrite refusal was not
  added — re-running and replacing the record is the normal case. Writing either file already requires
  `from_live_run=True`, so only the live runner can produce a line.

## 2026-10-28 — Third audit: liveness fail-closed by construction, one grant preflight, and the rest

The audit (F-1 … F-12) found the preset/settings model holding — the open-egress invariant intact, all
eleven previous findings closed — and two highs that were the same defect in the same question. **"Is this
project live?" had now been answered wrongly in three audits running** (F3: `rm` succeeded during a live
session; F2: the launcher PID was the only signal, so a dead launcher hid running containers; F-1: the fix
for F2 *replaced* the session.json signal with container labels, so a session still in `prepare()` became
invisible again; F-2/F-10: a failing `podman ps`, a missing binary or unparseable output all returned "no
containers"). So this round was two structural fixes plus the rest, not twelve patches.

- **One liveness predicate, fail-closed by construction.** `session.project_is_live(settings, podman, name)
  -> (live, why)`. Every signal is consulted and **any** of them says live; an unreadable signal **also**
  says live, with the reason named. Used by `project set`/`rm`/`reset-state`/both `accept-*` and by
  `ab run`'s already-running warning, so there is one answer, not five. A session run dir whose metadata
  cannot be attributed to a project counts as live for *every* project (and names the session, suggesting
  `ab session gc`) — the alternative was parsing the project out of the session name, which is exactly the
  kind of inference that got this wrong three times. There is still no `--force`.
- **Podman stopped swallowing failures on safety paths.** `podman.run` turns an `OSError` into an `ab:`
  error (a missing binary was a traceback); `containers_json` and `ids` raise on a non-zero exit or
  unparseable JSON instead of returning `[]`. `_check_live_stack_is_ours` therefore refuses when `ps` fails
  rather than passing vacuously, and `teardown` warns per kind when a listing cannot be read instead of
  reporting a clean teardown.
- **The fail-open sweep.** Every `check=False`, bare `except` and `or "[]"` in `agentbox/` was classified by
  what a swallowed failure decides. Fixed: an unreadable `.git` *file* left that repo's hooks/config
  uncovered and started anyway; an un-lstat'able candidate in `hardlink_masks` left another hard link to a
  masked secret unmasked; an un-stat'able bind source read as "not a socket"; an unreadable cover identity
  was omitted from `cover_ids`, so the gate's rename detection silently did not cover it; `sessions()`'
  network listing and `_young` both read a failure as "nothing there". `ENOENT` is the one tolerated failure
  at each site, and only where absence is itself the answer. Left as they were, with the reasoning recorded
  in the commit: `egress.host_addresses` (empty makes `squid_conf` refuse), `gate.covers_intact` (an
  unreadable cover reads as "not intact"), `grantcheck`'s walk handlers (each unreadable entry becomes a
  warning), and the end-of-session scan's broad `except` (it informs after the session ended and must not
  stop the removal).
- **One grant preflight, and two senses of "covered" pulled apart.** `ab project check` built its own mount
  plan and its own covered predicate while a session built another, so `check`'s verdict was not `run`'s.
  `grantcheck.preflight(settings, name, entry, *, plan=None)` is now the only entry point, and `ab run`
  passes the plan it already built. Separating the two sets fixed a real under-report: a session passed the
  *gate's* covered set to the scan, which includes the read-only covers, so a non-empty
  `.git/hooks/deploy.key` was invisible to it — a read-only cover stops writes, not reads. The scan uses
  `mounts.hidden` (masks, mask dirs, dev-swap targets); the gate uses `mounts.covered` (that plus the
  read-only covers).
- **Acknowledgements are honoured, and a tightening is never blocked.** `ab project set` demanded
  `--i-understand-grant-exposure` again on every edit to a project with an accepted exposure, including
  `--egress locked`, which only makes the project safer. Now: findings matching the acknowledgement proceed
  silently; findings that changed refuse an edit that **grants something new** (naming what is new, changed
  or gone) and let through one that grants nothing new, with the change reported; the flag re-accepts and
  prints what is newly accepted. `ab project add` is unchanged — a new project has nothing to be safer than.
  The same rule was applied to the history-secrets acknowledgement, which had the same defect.
  **Shape change:** `grant_exposure_accepted` now stores the accepted findings' *signatures*, not only
  their fingerprint, because "refuse with a diff" has to know what was accepted. The fingerprint is derived
  from them, so `show` and `check` print the same short id as before, and an acknowledgement stored as a
  bare fingerprint (every existing one) still works — it just cannot be diffed, which both commands say.
  One key, so there is no second place to drift.
- **`projectkeys.loosenings`** is the one answer to "does this edit grant anything new?", used by the two
  acknowledgement settlers and by `set`'s report. Conservative so that *empty* can be trusted: ordered keys
  compare on their order, a list setting counts unless the new value is a subset of the old, any other
  security-relevant change counts, and a grant counts unless it is already inside a grant with the same or
  wider access. `preset` is not compared as a value (a preset change shows up in the settings it resolves
  to); `root` is compared as a grant.
- **Podman access is a capability set, not a ladder.** `none < observe < dev < exec` made a ceiling of
  `{tier = "dev"}` *allow* an override of `{tier = "observe"}` — but observe reads the live host stack while
  dev runs the project's own sandboxed one. `podman_capabilities` maps each spelling to a set
  (`dev-stack`, `live-observe`, `live-exec`) and "looser" is "not a subset", so a dev ceiling refuses
  observe and an observe ceiling refuses dev.
- **`compose_project` is explicit only when it differs.** The waiver was `"compose_project" in entry`, so
  storing the default (what `--compose-project shop` writes on project `shop`) turned off the live-stack
  ownership check while changing nothing about what is observed. `show` no longer calls that explicit.
- **A read-write grant may not sit inside the same project's read-only grant** (the deeper mount wins, so
  the path would be writable while `show` lists it read-only), nor may one path be declared as both. The
  other direction stays allowed: read-only inside read-write is tighter than the display, not looser.
- **`dev_images` may not match agentbox's own image names**, which is what catches `*` and `localhost/*` —
  patterns broad enough to cover every other local image. The dev-tier notes now list the project's actual
  patterns instead of saying "unless the project lists them".
- **The settings table's `security` column was a column nothing read.** Rather than delete it, it now
  decides which settings `loosenings` compares, which overrides `show` marks as loosening their preset,
  what `set` reports about the edit it made, and an invariant: `clears` implies `security`. That invariant
  caught `secrets`, which was cleared on a preset change while marked not security-relevant (it decides
  whether secret files are masked; that it does nothing *today* is what the `inert` column says), and the
  comparison caught that `observe_logs`/`compose_project`/`dev_images`/`mask_skip`/`swap` were skipped
  because they are absent from the effective dict — so `set --observe-logs` had counted as granting nothing.

**F-12 was never supplied.** The hand-off listed it as "the grouped cleanups" with no text, the same gap as
F9 last round; nothing was done for it. F9 itself stays as recorded in TODO.md.

**Test-only change worth noting:** several session tests called `prepare()`, whose pre-session backup needs
`rsync`, which the agentbox sandbox has not got — so they could not run while this work was being done.
Those that do not test the backup now call `prepare(do_backup=False)`, which took the sandbox's unrunnable
count from 132 to 121.

## 2026-10-28 (later) — `podman network ls` never worked, and F-12

**The template podman 5.7 rejects.** `sessions()` ran
`podman network ls --format '{{.Name}} {{index .Labels "agentbox.session"}}'`, which podman 5.7 refuses:
"error calling index: cannot index slice/array with type string". The call passed `check=False`, so it
failed silently — **network-based session detection had never worked** — and the fail-open sweep turned the
silent failure into a raise, which broke `ab session ls`/`kill`/`gc`/`preview` and the itest's leftover
checks (9 failures, one cause). Networks are listed as `--format json` now and the labels are read in
Python; that report's keys are lowercase (`name`, `labels`), unlike `ps --format json`.

A `--format` template is a contract with podman's internals *per subcommand* — `index .Labels` is fine on
`image inspect` and refused on `network ls` — so three things now stand against this class:

- **The fake podman refuses what real podman refuses** (`REJECTED_FORMATS`, quoting the host's own message),
  instead of answering every `--format` with the same canned string. That is why no unit test could catch
  it: the fake accepted a template real podman never would.
- **`tests/unit/fixtures/podman_network_ls.json`** is real host output, so the shape the parser reads is the
  shape podman prints.
- **`tests/manual/podman_formats.sh`** runs every `--format` the code issues against real podman,
  read-only, and a unit test asserts every `--format` literal in `agentbox/` appears in that script (plus
  that every podman subcommand in it is a reading one). Tim runs it on the host; it is the only check that
  can see this class for real.

**Were the other swallowed calls ever working?** Five of the six fail-open sites the sweep fixed are pure
filesystem (`_gitfile_target`, both `hardlink_masks` lstats, the mount audit's stat, `cover_ids`, `_young`)
— no podman, and each demonstrably works (masks, covers and gc behave on the host). The sixth was this
network listing. Of the podman readers made strict in the same round, only `ps -a --format {{.Names}}` and
`ps -a --format json` have direct evidence from the host (the itest waits on non-empty output from the
first; `ab session ls` printed a session's container and state, which needs the second). `network ls`,
`pod ps` and `volume ls` with `{{.Name}}`, and the `network inspect`/`inspect`/`image inspect` templates,
are standard documented formats but were **not** verified here — that is exactly what the script is for.
`tests/integration/harness.py` had the same swallow in `leftovers()`/`leftover_images()`/`all_volumes()`: a
rejected template there would have made every leftover check pass vacuously, so those listings now raise on
a non-zero exit (the call sites that legitimately tolerate failure, such as `image exists`, are untouched).

**F-12, the grouped cleanups.**

- **`swap` has a CLI flag** (`--swap TARGET=STANDIN`, repeatable). It was security-relevant, hand-edit-only
  — against `projects.toml`'s own header — and yet `--unset swap` existed to remove a key no command could
  set. The flag's value goes through the same validator, which matters most for `ab init`, where
  `_apply_project_settings` is the check that runs *before* anything is scaffolded.
- **A project's swap merges with the default** `.env` → `.env.dev` instead of replacing it. Replacing it
  meant adding one `.env.local` mapping silently stopped `.env.dev` standing in for `.env` — the mapping
  every `ab init` project is built around. `mounts.effective_swap` is the one computation, idempotent, and
  called at every boundary that reads a swap. A mapping for the same target still wins; what is no longer
  expressible is "ignore `.env.dev` even though it exists", which no project wanted.
- **The ceiling refusal names the right limit.** It said "the preset's own value is False" for
  `observe_logs`, which no preset sets — the limit there is the settings table's tightest value. It now says
  which of the two it is, and the same fix covers a setting the ceiling preset simply omits.
- **Dead parameters removed:** `cli._grant_kw(s, _reg, exclude)` (both ignored since `paths.check_overlaps`
  took over cross-project overlap, while passing them read as if they still scoped the check), and
  `session.history_secrets(..., swap, ...)` / `_history_masked(..., swap, ...)`, which fell out of use with
  the next item.
- **`mounts._masked`'s `name in swap_targets` arm is gone.** Since F6 every swap target must itself be a
  masked name, so the pattern test that followed already answered True. Removed with a test proving the
  deadness first (CLAUDE.md's rule), which is a property of the validator rather than a coverage claim:
  every swap the validator accepts has only masked names as targets.

## 2026-10-29 — The host-owned agent profile, and the inbox

Two commits. The research behind them is in this session's report; the shape it argued for is what was
built.

**The scan learned about agent files.** `.claude/` and `.omp/` (whole), plus `CLAUDE.md`, `AGENTS.md`,
`.mcp.json` and `mcp.json` by name, are "files that run later" now. A skill, hook, sub-agent or MCP server
a session adds to a repo is read by the next session and by the user's own agent outside agentbox — the
same class as a Makefile and arguably sharper, being instructions something will follow. `lockdown` already
covers those paths read-only, so this reports what every other preset leaves writable.

**The profile: `~/.config/agentbox/<agent>/profile/`, snapshotted and mounted read-only.** Modelled on OMP's
`versions/<v>/` snapshot, and the reasoning is the same: pin what a session got, so it cannot change under
it and can be named afterwards. The tree is hashed by content (paths, executable bits, bytes — no mtimes,
`.git` excluded), copied once per hash to `<data>/profiles/<agent>/<hash>/`, and mounted read-only at the
agent's load paths. Four consequences, each deliberate:

- **It loads under every preset, lockdown included.** Host-owned is a different trust class from
  repo-shipped: the threat model is about a repository (or a prompt-injected agent) planting something a
  later session runs, and the profile is neither. This is the first thing in the design that lockdown
  deliberately *does* load.
- **A session cannot teach itself.** The load paths are read-only, so Claude's user-level skill/CLAUDE.md
  writes fail. That is the point: what used to accumulate silently in a per-project config dir now has to
  go through a person.
- **No project override layer in agentbox.** Project-level customisation is the repo's own `.claude`/`.omp`,
  which already exists, is committed, is reviewed in the normal way and is now reported by the scan. A
  third layer would have meant precedence rules with nothing to decide them.
- **No symlinks in a profile.** A link would be followed when the snapshot is copied, so a file outside the
  profile would end up mounted in every session. Any link refuses the session, by name.

**`settings.json` stays a copy, not a mount.** Claude Code writes it itself — the adapter has recorded
`skipDangerousModePermissionPrompt` there since 7 Oct — so a read-only one would fail at every launch. It is
copied from the profile at each start: the host profile stays authoritative, without pretending the file is
immutable. This was the one "test whether it tolerates read-only" question, and the answer was already in
our own code.

**The inbox: `<data>/<project>/<agent>/inbox/`, read-write, never loaded.** Mounted inside the agent's own
config dir so it is in front of the agent, at a path no loader reads. It is per project and persistent — except under
`lockdown`, where it lives inside the session's own ephemeral state and is deleted with it (29 Oct
follow-up; the first version kept it, on the argument that an unloaded queue cannot weaken lockdown, and
Tim's call was that "the session keeps nothing" should hold without exceptions). The agent is told which of
the two it has, so it does not write a skill believing someone will read it, and teardown says how many
items are going. At teardown each new item in a *persistent* inbox gets a provenance sidecar (project, session, timestamp, preset, egress, agent) and
the count is printed; teardown is the only moment the host knows which items are new, since nothing hooks
the agent's writes. Provenance matters because an item is read later, out of context, and `egress open` in
particular deserves a closer look.

**Claude's memory shortcuts, measured against the new shape.** `#` aimed at the *project's* `CLAUDE.md`
still works (the repo is in the grant, and the scan now reports the change). `#` aimed at the *user-level*
`CLAUDE.md` fails, because that file is generated per session and read-only. It cannot be redirected —
nothing intercepts the write — so the session notes state both halves and name the inbox. Routing it
automatically would need Claude Code to support a configurable memory path.

**`ab profile harvest` / `promote` / `dismiss`**, read-only by default. Lists unreviewed items across every
project that has an inbox, registered or not (an item outliving its project is exactly what must still be
reviewable), marks open-egress provenance, and groups by name and content hash so near-duplicates show up
as one line. `promote` copies into the profile and commits with the provenance in the message; the
destination is explicit (`--as`) unless the item is plainly a skill directory, because promoting writes into
the one thing every session loads. The profile is a git repo (initialised on first use), so `git log` is the
history of what the agent has been taught, and the session log records the commit beside the hash.

**Project removal, made explicit.** `ab project rm` keeps the code, the agent state, the inbox and the
backups — it only drops the registry entry — so re-adding the name silently reattached a project's memory.
Both ends now say so: `rm` prints what stays and how to delete it, `add` prints the state it reattached.
`ab project purge <name> --yes` is the only command that deletes state and inbox, and it prints the number
of unreviewed inbox items first.

**OMP's load paths are not wired, and that is reported rather than guessed.** A profile for OMP would occupy
`agent/{skills,rules,prompts,agents,commands}` read-only, which is where autolearn writes. Whether
autolearn's output directory can be pointed at the inbox could not be determined from inside the sandbox
(`~/.omp` is off limits by this project's own rules, and OMP is not public), so `profile_mounts` is empty
for OMP: breaking autolearn silently was the one outcome to avoid. The inbox, the snapshot, the provenance
and the harvest commands all work for OMP today. The question and four options are in `docs/TODO.md`, and
the itest carries the OMP load-path cases as skips that name the reason.

**Follow-ups the same day (29 Oct).** Four small ones, from reading the result:

- **`rsync` is in the agent images now.** agentbox's own test suite shells out to it (the pre-session grant
  snapshot is `rsync --link-dest`), so `make test` run *inside* a session could not exercise any code path
  that prepares a session: 111 of its tests errored on the missing binary. `profile.py` itself does **not**
  use rsync (it copies with `shutil`), so the profile needed no install-doc or preflight change — but the
  check turned up that rsync has always been a hard *host* requirement of `ab run`, undocumented, and that
  its absence was a `FileNotFoundError` traceback. `docs/INSTALL.md` now lists it, and `backup.py` reports
  it as a condition with the fix in it.
- **A lockdown inbox is ephemeral** (see above).
- **A redundant state `CLAUDE.md` is deleted, not queued.** If the injected block is taken out and what
  remains is byte-identical to the profile's own CLAUDE.md, the file holds nothing anyone added and
  queueing it would be asking the user to review their own seed. An inbox full of copies is how a review
  queue stops being read. The adapter decides (`redundant_state_copy`), because only the code that wrote
  the file knows what a copy of it looks like.
- **The session log records `dirty`** beside the hash and the commit: three different questions -- what the
  session loaded, which reviewed state that came from, and whether the two had drifted. A session that
  loaded something in nobody's history is exactly what you want to see when a skill turns out to have
  misbehaved.

**Not built, on purpose: the curator.** Reviewing an inbox item is still a person reading a skill. An agent
whose job is that review wants a project of its own (the profile read-write, a reviewed prompt, a record of
what it rejected); `docs/TODO.md` describes it as the follow-up. Harvest should be lived with first.

## 2026-10-29 (later) — OMP loads the profile; autolearn keeps its own directory

The question that held OMP's profile back is answered, from the public source Tim pointed at
(`github.com/can1357/oh-my-pi`: `packages/coding-agent/src/autolearn/managed-skills.ts`,
`discovery/builtin.ts`, `docs/skills.md`): **autolearn writes only to `<agentDir>/managed-skills`**, never
to `<agentDir>/skills`, and both directories are discovered unconditionally. That is the whole basis for the
change, so `omp.AUTOLEARN_DIR` names it in one place with the citation beside it.

- **The authored paths carry the profile, read-only:** `agent/{skills,rules,prompts,agents,commands}` from
  `~/.config/agentbox/omp/profile/`, in every preset including lockdown — the same deal Claude has. Taking
  `agent/skills` read-only no longer costs autolearn anything, because it was never writing there.
- **`agent/managed-skills` is per session.** The session gets it empty every time, from its own run dir, and
  at teardown everything in it is moved into the project's inbox as `learned-<name>` with the usual
  provenance sidecar. A skill the agent wrote itself is a *proposal*: it goes to the review queue, not into
  what every later session loads. Nothing it learned survives into the next session unpromoted, and a
  lockdown session keeps none of it (its inbox is ephemeral too). Autolearn is unaffected — it writes where
  it always wrote, and the output stops being invisible.
- **The session notes say so**, per agent rather than generically: OMP is told where its learned skills go
  and that the authored directories are read-only; Claude is told about its `#` shortcuts. That paragraph
  used to be Claude-specific text shown to OMP sessions as well, which was simply wrong — OMP reads neither
  CLAUDE.md nor a `#` shortcut (`Adapter.extra_profile_notes`).
- **Mount points under `~/.omp/agent`** are created by the launcher, like Claude's: `Adapter.state_mirrors`
  says which container paths mirror the per-project state dir, so `_own_mount_point` works for both agents
  and the end-of-session state scan does not report the runtime's own mount points as changes.

**What the builder could not verify.** Whether the *installed* OMP is recent enough to have the split.
`~/.omp` is off limits to an agentbox session by this project's own rules, and is not visible inside one;
the attempt was refused, correctly. So the five read-only mounts are wired on the strength of Tim's reading
of the source, with the check left to him (`grep -rl managed-skills ~/.omp/versions/*/`) and the one-line
revert named in `docs/TODO.md`. The risk if the installed build is older: autolearn's writes to
`agent/skills` would be refused — visible, reversible, and on a feature whose output has never appeared in
that tree (the 30 Sep snapshot in `tests/fixtures/omp/tree.txt` has no skills directory at all).

**Also, the scan learned four more "runs later" directories:** `.agents/`, `.codex/`, `.opencode/` and
`.github/skills/`. A repo can feed more than one agent, and unlike `.claude`/`.omp` these are not covered
by lockdown at all, so the report is the only thing that would mention them.

## 2026-10-29 (later still) — One live session per project

Two sessions of one project shared its agent state with no locking: Claude's `.claude.json` and settings,
OMP's `agent/`, and the inbox, all last-writer-wins. `ab run` warned and started anyway, which is a label on
a problem rather than a fix (it was `docs/TODO.md`'s "real fix" item). Now a project has one session slot.

- **The lock** is a file in the project's state dir (`<data>/<project>/session.lock`), created with
  `O_EXCL` so two `ab run`s racing cannot both win, holding the launcher's pid (with its start time, so a
  recycled pid cannot impersonate it) and the session id once there is one. `agentbox/projectlock.py` is
  file mechanics only; judging a holder needs podman, and that judgement lives in `session`.
- **Released on every exit that can run code**: `teardown()` releases by session id, and teardown is on
  every path -- normal exit, an exception in `prepare()`, SIGINT/SIGTERM/SIGHUP (`_guarded` handles all
  three), `ab session kill`, `ab session gc`. `ab run` also holds its own handle, for the window before the
  session has a name. SIGKILL cannot release anything, which is what the stale check is for.
- **Stale means its launcher is gone AND nothing of its session is running or starting.** A live launcher is
  never overruled, even with no containers left: a session in `prepare()` looks exactly like that, and this
  is the question three audits got wrong by guessing (F3, F2, F-1). So a *hung* launcher holds its project
  until `ab session kill` ends it -- the one action that can actually stop it; tearing down containers it
  does not have would free nothing. That is a deliberate departure from the brief, which said "pid dead or
  session containers gone".
- **An unreadable podman frees nothing.** `sessions()` raises, and the run stops with that error rather
  than stealing a lock it cannot justify.
- **A backstop for a missing lock:** a running session of the project with no lock file at all -- one
  started before this existed, or whose lock was removed by hand -- also refuses, naming the session. Found
  by an existing test that kept passing when it should not have.
- **Two facts the lock itest established on its first real run** (29 Oct): `ab run` passthrough goes to the
AGENT unless `--shell` is given, so three of these tests ran `claude -c "echo ..."` and died with a 401 on
the harness's fake token (one `run_shell` helper now, so the form cannot drift); and the **agent container
is named after the session itself** (`<session>`), with only the sidecars taking a suffix
(`<session>-proxy`). A test looking for a `-agent` name found nothing. The unit fixtures said `-agent` too,
which was harmless -- the code keys off the `agentbox.role` label, not the name -- but it encoded a false
fact, and `ab attach` does use the name podman reports, so the shared `ps_json` helpers now produce the
real shape.

**An itest for the lock** (`tests/integration/test_lock.py`) covers what the fake podman cannot: a session
started **on a pty**, so `ab run` takes its interactive path, then (a) a second run refused, (b) SIGHUP --
the closed-terminal case, an ssh drop or a killed tmux pane -- leaving no lock and no containers, with the
logs and scan still kept, and (c) SIGKILL. (c) is two steps, because that is its real shape: while the
agent is still running the next run is *refused* (SIGKILL cannot stop a container, and a live session is
never reaped out from under anyone); once the agent is gone, what remains is a husk, which the next run
reaps and reports. The signal is sent explicitly rather than by closing the pty master -- the launcher runs
in its own session, so there is no controlling terminal for the kernel to hang up.

**`ab attach <project>`** is the way back in: `podman attach` on the session's agent container, the same
  stdio the launcher has. If the launcher's own terminal is still open, both are attached to the one agent;
  that is what re-attaching to a process means, and the multiplexed version is still `ab ws` (step 7).
- **Users name projects, not sessions.** `ab attach web`, `ab session kill web` (ids still accepted),
  `ab session ls` leads with the project and shows `id <session>` at the end, and the idle warning names the
  project. The session id keeps its `-N` suffix and stays in logs, container labels and inbox provenance,
  where it identifies one run among several over time.
- **No implicit registration.** `ab run` on an unregistered name prints the `ab project add` command to run,
  with the root filled in from the repos dir when something is actually there and a placeholder when it is
  not. A project names a grant the agent gets read-write; that is a decision, not a default.

**Harness defaults, so a test cannot end without a verdict** (29 Oct). Two ways a CLI test can fail to
produce one, both of which happened here:

- **stdin.** `ab run` reads stdin when it has no TTY, so a test whose refusal stops working reads from
  whatever stdin the runner had -- a terminal, in a developer's shell -- and blocks. Every in-process `ab`
  now gets an empty, already-at-EOF stdin (`helpers.SettingsCase.ab`, which also replaced seven
  near-identical per-file helpers), and `tests/integration/harness.py`'s `ab()` passes
  `stdin=subprocess.DEVNULL` unless a test gives it `input`.
- **waiting.** A session that gets further than a test intended waits on something real -- `_wait_proxy`
  polls for `ready_timeout`, 60s -- and several of those is a suite that looks hung. Every in-process `ab`
  has a deadline (SIGALRM) and passing it is a FAIL naming the command and everything printed up to that
  point; the integration harness turns `TimeoutExpired` into the same thing instead of a traceback.

`tests/unit/test_harness.py` pins both, including the case the default prevents: with the default opted out
of and a stdin that never reaches EOF, the run ends as a failure rather than hanging. A harness guarantee
that nothing checks is one that quietly lapses.

**A correction.** When mutation runs stopped producing verdicts earlier, I put it down to the stdin block.
That was wrong in this sandbox: stdin here is already at EOF, so `read()` returns at once. The real causes
were a background job killed for low memory, and `_wait_proxy` waiting 60s per test once a mutated refusal
let the run proceed. The stdin hazard is real on a terminal and the default is still right -- but it was
not what I had just observed, and I said it was.

**Two weak tests found while doing this**, both of the same kind as the ones the itest turned up: an
assertion that matched `podman volume ls` as if it were a removal (so "teardown really ran" was vacuous --
`ids()` issues those listings itself), and the `ab run` warning test, which passed because `gc` happened to
reap the session first. Both now assert on the specific containers and networks removed.

## 4 November 2026 -- the scan reports where HEAD and the refs went

A session can end with a clean work tree, no new file and no new object, and still have changed what the next
git command in the repo does: `git switch`, `git reset --hard`, `git branch -f`, `git branch -D`. Every signal
the end-of-session scan had was a file hash or a commit newly reachable from some ref, so none of those showed
up at all. An agent whose work ends on a moved branch -- which is the normal shape of a test-writing agent --
left nothing in the report but `commits added this session: N`.

`scan.snapshot` is now version 3: refs are kept **by name** (`byname`), with HEAD's object and its symbolic
ref, alongside the flat object list version 2 wrote. The flat list stays because it is what the new-commit
search negates with, and because a session started on the older code is reported by this code at its teardown
-- such a start state has no `byname`, and the report says it cannot compare rather than calling every ref new.

`report` then names, per repo: refs created, deleted or moved (with how many commits the move added and how
many it **took off**, from `rev-list --count --left-right`), and HEAD on a different branch or detached.

**What goes in the summary.** A branch moved forward is what work looks like, and `commits added this session`
already says it happened, so a fast-forward is in the full report only. The summary gets what is surprising: a
ref deleted, a ref rewound (commits dropped), a move whose old tip is no longer in the repo, and HEAD
somewhere else. Otherwise every session that commits would carry a summary line and the summary would stop
being read.

**The base branch is the exception.** When the project names the branch its work lands on, that branch's new
commits are listed one by one -- short id and subject -- and summarised whatever it did, including a plain
fast-forward. That branch's commits are the session's product; a count says nothing about what it is. Capped
at 50 lines. A commit subject is the agent's own text, so it is held to the same rule as an added line: if
the host hook's pattern matches a subject, the id is printed and the subject is withheld.

The grep-with-the-hook's-engine call is now one helper (`_grep`), used by both the added-line scan and the
subject check, so the two cannot drift into different regex dialects.

**Not wired yet:** nothing sets `base_branch`. `report` takes it, and teardown reads it from the scan state
written at session start (so `ab session kill` and `ab session gc` name the same branch the launcher would),
but where the value comes from belongs to the agent-config work that needs it -- one line when that lands.

## 4 November 2026 -- running without the profile: `ab run --no-profile` and `profile = "off"`

Two switches, because they answer different questions. `--no-profile` is "not this run" -- reproducing
something without the user's instructions in the way, or telling an agent's own behaviour apart from a
skill's. `profile = "off"` on the project is "not this project, ever". When both say off the log records the
flag, since that is the one just typed.

**Off means off at every door.** The profile reaches a session through five of them, and skipping four would
have been worse than skipping none, because the result would have looked bare without being bare:

| door | with the profile off |
|---|---|
| the read-only profile mounts (`skills`, `agents`, `commands`, ...) | not mounted |
| items COPIED into state instead of mounted (Claude's `settings.json`, which Claude writes to) | not copied |
| the profile's own `CLAUDE.md`, folded into the generated per-session instruction file | not read |
| OMP's `~/.omp` `plugins`/`repos`/`pylibs` snapshot and the `versions/<v>/` dirs serving them | not mounted |
| the container image | the harness image, never a user layer |

Nothing is read either: no snapshot is taken, no profile git repo is created, no legacy seed is migrated and
the state-to-inbox migration is skipped. A run that does not load the profile must not be deciding what the
profile looks like for the next run that does.

**What stays.** agentbox's own session notes -- they describe the sandbox the agent is in, which is not the
user's profile and is not optional. For OMP, `agent/config.yml`, the MAGS-CodeDev wrapper and the Playwright
cache stay too: those are not extensions, and OMP does not start without them. The inbox stays (it is
agentbox's, and nothing loads it anyway) and so does autolearn's own `managed-skills` directory.

**The image.** `profile.user_image(settings, agent)` is the hook point for the planned
`agentbox-base -> agentbox-<agent> -> user layer` chain, and it returns "" today. The launcher asks it in
`session.Session.image`, and `--no-profile` returns the harness image without asking: a user layer is built
FROM the harness image and is profile content like a skill is, so "no profile" that still ran the user's own
build of the agent would be a lie. The hook exists now so the guarantee holds the moment something builds
one, rather than being remembered later.

**`profile` is not security-relevant, and that is load-bearing.** The key has an order (off is less than on)
but turning the host-owned profile on grants no capability -- it is host-owned and trusted by design, which
is why it has always loaded under lockdown. A ceiling preset checks every ordered non-preset key, so marking
it security-relevant would have made `ab project set lk --profile on` an error while an *unstored* lockdown
project resolved to "on" anyway: a rule meaning two different things depending on whether the default
happened to be written down. So `presets.ORDERED_NON_SETTINGS` now takes ordered keys that are
**security-relevant**, with the rule stated -- a ceiling bounds a project's security posture, and a key that
grants nothing has no posture to bound.

**The old omp-env base image's own container clients are not used by anything** (asked alongside this work).
`omp.PATH` puts `/usr/local/bin` ahead of `/usr/bin`, and `images/omp/Containerfile` installs the pinned,
checksummed podman-remote 5.7.0 there precisely to shadow the base image's Debian client, whose major
version does not match the host service. `required_tools` -- the list `ab selftest` checks inside a real
session -- is `bash, git, omp, bun, python, chromium, podman, podman-compose`, and the compose tool comes
from `images/requirements.txt` via pip, not from the base. So no agentbox path invokes a container client
that the base image provides, and the image restructure can drop them.

## 4 November 2026 -- the personal image layer, and why it is keyed on the harness image ID

`ab image build <agent>` builds a `Containerfile` from the profile on top of the agent's harness image
(`agentbox/userimage.py`). The decisions worth writing down are about what it is keyed on and what it is
checked against.

**The tag is keyed on the harness image ID plus the Containerfile, not on the profile hash.** Three
consequences, all wanted: adding a skill does not invalidate a built image (the profile changes constantly;
the image's inputs do not); editing the Containerfile does invalidate it; and rebuilding the harness image
invalidates it. The **ID** rather than the `:latest` tag it was built from, because that tag moves -- a tag
would make the key look stable while what is underneath changed, which is the exact failure this is for.

**A layer built on an older harness image is never run.** When the key does not match, nothing is tagged
under it, so `ab run` reports `personal layer out of date: ab image build <agent>` and runs the plain
harness image. Running it anyway was the alternative, and it means the agent CLI, the podman client and the
toolchain under a session are whatever they were the last time someone remembered to rebuild -- silently,
because the tag still resolves. A session that is one warning short of personalised is a much better
failure than one that is quietly months old.

**Four image properties are compared against the harness image:** `USER`, `ENTRYPOINT`, `CMD` and `PATH`.
They are how the launcher's contract with the image is expressed -- the wrapper runs through the entrypoint,
the agent binary is found on PATH, the container runs as the host user via USER plus `--userns=keep-id`.
`PATH` is in there because it is how "the agent binary path" is checkable from `image inspect` at all:
prepend a directory and `claude` is whatever is in it. The binary is then actually *run*: the built image is
started once, offline, and must report the agent version the harness image is pinned at and carry `git`,
`rg`, `python3` and the podman client.

**A rejected build is never tagged.** It is built under `<ref>-candidate`, checked, and only then given the
real tag. So a bad edit cannot take away the layer that was working: the failure is a message listing every
reason, and the previous image is untouched.

**`image inspect` is read as JSON, in Python**, by both this and the session's CLI-version check -- which
was a Go template (`{{index .Labels "agentbox.cli-version"}}`) until now. The template works on
`image inspect`; the point is that two readers of the same label should not reach it two different ways, and
`podman network ls` already taught this project what a per-subcommand template contract costs.
`podman image exists` answers by exit status, and 0/1 are the only answers taken: anything else raises
rather than reading as "no", so a podman that cannot answer does not look like a missing image.

**A correction, from the first host run** (`ab selftest`, 4 Nov). A profile that holds a `Containerfile`
nobody has built yet reported `personal layer out of date` on every session. "Out of date" is only true of
a layer that exists and no longer matches; for one that was never built it sends the reader looking for an
image that was never there. The two cases are told apart by the `agentbox.user-layer=<agent>` label
`ab image build` puts on what it builds (`userimage.any_built`), and the never-built message names the
`Containerfile` in the **profile** rather than in the snapshot, since that is the file to edit or delete.
The label query is what makes it per-agent: without it, an OMP layer would make Claude's unbuilt
Containerfile read as out of date.

Two things fell out of adding that query. The fake podman now honours `--filter label=` on `images`,
because a fake that answers every filter with the same list cannot tell "no layer" from "some other
agent's layer" -- the same defect class as the `network ls` template. And the image-gc test's fixture
images carried none of the labels agentbox's own query filters on, so they only matched because the fake
ignored the filter; the fixture is now what podman would really return for that query.

## 4 November 2026 -- `make omp-live` has to say why it failed

The same host run had `make omp-live` fail with one line: `FAIL 1. OMP answered AB_OK through the proxy`.
Three completely different things produce that line -- the model was never reached, the model answered
slowly and the run was cut off, or OMP answered something other than what was asked -- and the verdict
distinguished none of them. We learned the truth (stdout was empty; two model calls took 67s and 80s) by
reading the raw sections by eye. A live check that cannot say why it failed makes the next person re-run it
to learn what the last run already knew.

So the verdict now names the case (`stdout was empty (exit 0, 147s)` / `no AB_OK line (…, 3 line(s))` /
`did not finish in time (900s)`), and an INFO line reports how many model requests went through the proxy
and how many bytes, with a pointer when none did (the model is down, or its host is not allowed) or when
it was slow enough to be the suspect.

**And a timeout no longer costs the whole report.** It used to raise out of `main`, so the first attempt
died on step 1 and never ran the key-leak scan or the teardown check -- the two checks you most want after
a run that left something behind. It is still a FAIL naming the command (the harness guarantee from 29
Oct), but one the rest of the run survives.

## 4 November 2026 -- a layer is checked against its own base, not against a list

The first real `ab image build claude` was **rejected**: "missing from the image: rg". `rg` is not in that
harness image either -- the Claude image is still `FROM localhost/claudecode`, and ripgrep arrives with
`agentbox-base`, which is not under it yet. So the layer was being held to a standard its own base fails.
`ab image build omp` succeeded at the same time only because omp-env happens to ship ripgrep.

The defect was absolute-versus-relative. Everything else in `verify` already compares against the harness
image -- USER, ENTRYPOINT, CMD, PATH -- and the tool and version checks were the two that did not. They do
now: the harness image and the candidate are each probed once, offline, and only the **difference** is a
failure. A layer can be asked not to have broken anything; it cannot be asked to fix its base.

Three cases follow, each reported as what it is rather than as the layer's fault:

- a tool missing from both images is no finding at all;
- a tool the harness has and the layer lost is "`rg` present in `<harness>` but not in this layer";
- the two agreeing on a version that differs from the harness image's own `agentbox.cli-version` label is
  "the harness image is off its own pin; rebuild it" -- a `make <agent>-image` problem, and blaming the
  layer would send the reader to the wrong file. Likewise when the check cannot run in the harness image at
  all: then the layer simply cannot be compared, and that is what it says.

The fake podman gained a per-image `run` answer for this (`FAKE_PODMAN_RUN_OUT_BY_IMAGE`). One canned
answer for both probes makes every comparison vacuous -- a tool missing from both reads as a tool the layer
kept -- which is the same shape as answering every `--format` with one canned string.

**What `ab image build omp` proved on the way:** the happy path works end to end on real podman. The
layer installed neovim and set `EDITOR`/`VISUAL`, was checked, tagged, and is now what OMP sessions run.
`ENV` additions are deliberately not in `PINNED_CONFIG` -- only `PATH` is, because it decides which binary
`claude` or `omp` resolves to -- so setting an editor is allowed and moving the agent is not.

**What this was diagnosing, for the record.** `make itest` at the same commit runs the *real* `omp -p
--no-title 'Reply with exactly: STUB_OK'` against a stub model and asserts the exact answer, `OMP_EXIT=0`,
the model POST carrying the session key, and the session history on the host
(`test_step3_omp.test_omp_answers_through_its_model_config_with_the_key`). It passed. So agentbox at HEAD
drives `omp -p` to an exact-match answer, and the variable in omp-live is the real model server -- which
answered in 67s and 80s, took two turns for a one-line prompt, and gave three different outcomes in three
attempts. The known-broken `pi-statusline` extension is not it either: decisions.md has it broken upstream
since 15 Oct, and omp-live passed on 16 Oct with it already broken.


## 4 November 2026 -- the agent images build their own CLI, on agentbox-base

The restructure is finished: `node:26-bookworm-slim` -> `agentbox-base` -> `agentbox-{claude,omp}` ->
optionally a personal layer. Both agent images used to be `FROM localhost/{claudecode,omp-env}`, built
outside this repo, which meant a session ran whatever CLI those images happened to hold -- 56 and 59 days
old at the last check, and in OMP's case a version its own Containerfile did not ask for.

**The OS base is `node:26-bookworm-slim`, and node lives in the base rather than per agent.** Both agents
need node: Claude Code 2.1.x declares `engines.node >= 22`, and OMP is installed with npm. A pinned node
tarball in two layers is exactly the duplication the base exists to remove, and the official node image is
debian bookworm-slim with node already on it, maintained and checksummed by the node team -- so there is no
node checksum of ours to keep current. It is also the node major omp-env used, so OMP runs on the node it
has always run on. (Node 22 and not the newest LTS, which the query returned as 26.13.0: changing OMP's
node major is a separate decision with its own testing, and nothing here needed it.)

**Every pinned download is decided in the Makefile**, so "what version does a session run" is one file:
`OS_BASE_DIGEST`, `PODMAN_REMOTE_VERSION`/`_SHA256`, `BUN_VERSION`/`_SHA256`, `CLAUDE_VERSION`,
`OMP_VERSION`.

**A pin is asserted, not written down.** Each agent build runs the installed binary and greps its output
for the version it pinned, and only then puts that version on the `agentbox.cli-version` label. `make`
checks the built image against its own label afterwards too. This is the direct answer to omp-env's bug:
it declared `ARG OMP_VERSION=18.1.3` *above* its `FROM`, so the ARG was out of scope by the time
`npm install -g @oh-my-pi/pi-coding-agent@${OMP_VERSION}` ran -- it asked for 18.1.3, installed npm's
latest, and nothing said a word. A pin that is only written down is not a pin.

**Bun is pinned and checksum-verified.** OMP cannot load extensions without it
(`@oh-my-pi/pi-coding-agent@18.13.3` declares `engines.bun >= 1.4.4` and no node engine at all), so it is
a runtime dependency. omp-env piped `https://bun.sh/install` into bash, which installs whatever that script
serves and verifies nothing; this takes the same binary from the release with `ADD --checksum`, which podman
checks before it is unpacked. The published `oh-my-pi` package on npm is at 0.2.0 and is **not** OMP -- the
package is `@oh-my-pi/pi-coding-agent`, which is why the earlier lookup was so confusing.

**What omp-env had that is deliberately left out:** `podman` and `docker.io` (no agentbox path invokes
either, and the base's pinned podman-remote 5.x must shadow Debian's 4.3); `nano`, `vim`, neovim, the
pi-bridge lua config and `EDITOR`/`VISUAL`/`PI_NVIM_APPNAME` -- an editor is a personal choice and belongs
in a personal layer, which is where Tim's already is; `gnupg`; omp-env's `.bashrc` and global git identity
(agentbox passes a git identity through the environment). Kept: Chromium with its full runtime library set,
`python-is-python3` and debugpy, the `/root` credential guard before `/root` is opened to the session user,
and the `/root/.omp` symlink the absolute plugin links need.

**Two new invariants in `tests/unit/test_images.py`**, both for failure modes with no symptom:

- **an ARG with no default must be passed by the build.** Unsupplied, it is silently empty -- the same
  shape as declaring one above the FROM. The test reads every post-FROM defaultless ARG out of the
  Containerfiles and requires a matching `--build-arg` in the Makefile.
- **neither layer may carry a container client of its own**, checked against the apt install step.

The pin comparison in `ab image build` moved from equality to containment, because the label holds the
version (`2.1.318`) while the binary prints its own banner (`2.1.318 (Claude Code)`, `omp/18.13.3`).
Equality there would have failed every build; the build-time grep inside the Containerfile is the real gate.

**Not verified here:** `make` is not installed in a sandbox, so the Makefile and the three Containerfiles
are unexecuted. The tests check their text; the builds are Tim's.


## 4 November 2026 -- the restructure's first real build, and what it reported

`make base-image`, `make claude-image omp-image`, `ab image build` for both agents, both selftests
(71 pass / 0 fail / 1 skip each), `make test`, `make itest`, `make claude-live` and **`make omp-live`** all
pass on the host. omp-live is the one worth noting: it had been failing, and its browser and debugpy probes
both worked this time where both had failed before. The cause was the drift the restructure removes -- the
session was running OMP 18.1.11 out of a 59-day-old base while the host's plugins had moved on. Nothing in
agentbox needed fixing for it; the pinned image did it.

**One real finding from the build:** podman printed `one or more build args were not consumed:
[PODMAN_REMOTE_SHA256 PODMAN_REMOTE_VERSION]` on `make omp-image`. `OMP_BUILD_ARGS` still carried
`$(PODMAN_REMOTE_ARGS)` after the podman client moved into the base, so the OMP layer declares no such ARG.
Harmless in itself -- but a build arg nothing consumes is indistinguishable from a pin that is not being
applied where you think it is, which is the omp-env bug wearing different clothes. So `test_images.py`
checks **both directions** now: every defaultless ARG must be passed by the Makefile, and every
`--build-arg` the Makefile passes must be an ARG the Containerfile declares. The test resolves the
Makefile's `$(VAR)` indirection itself, with a third test asserting the collector finds something so the
other two cannot pass vacuously.

(A note on mutation testing: the first attempt at mutating these two checks weakened the assertion rather
than introducing a violation -- `assertIn(arg, passed | {arg})` -- which passes on a clean tree no matter
what, because there is nothing for the check to catch. The mutations that count introduce the violation:
put `$(PODMAN_REMOTE_ARGS)` back, or rename a declared ARG. Both reddened.)

**The warnings in the test log, triaged.** `make test` and `make itest` printed about ninety lines of
`ResourceWarning: unclosed file` plus tracemalloc notes, and two `MCP server "m"/"m2" failed to connect`.

- The MCP ones are a test's own design: `test_review_1001` plants `.omp/mcp.json` and `.mcp.json` declaring
  servers whose command is `sh -c "touch MARK_...; sleep 20"`, and asserts on whether the marker file
  appears -- it is measuring whether repo-shipped MCP config *executes*. OMP correctly reports the stub is
  not a real server. Expected, and the message is OMP's.
- The ResourceWarnings were **all in test code**; product code has no leak (the two `open()` calls outside a
  `with` in `sockguard.py` hand a log to `Popen` and close it, which an AST sweep of `agentbox/` confirmed).
  Cosmetic, then -- but a test log nobody can skim is how a real finding gets missed, and two have now been
  found by reading these logs. So the 36 leaking sites became `read_file`/`read_json` helpers in
  `tests/unit/helpers.py` and `tests/integration/harness.py`, and the affected modules run clean under
  `python3 -W error::ResourceWarning`. The `open(f, "w").close()` sites are left alone: they close.


## 4 November 2026 -- `base_branch` is a project key, and agentbox does not own the value

The scan could name a base branch's new commits one by one from the start, but nothing told it which
branch, so the parameter was exercised by unit tests only. It is a project registry key now
(`ab project set <p> --base-branch mags/integration`), recorded into the scan state at session START so
`ab session kill` and `ab session gc` name the branch the session was configured with even if the registry
is edited while it runs.

**Why a registry key rather than reading MAGS's config.** MAGS-CodeDev owns `settings.base_branch` in its
own `config.template.yaml`; the value is its business. agentbox needs only to be *told* the name. Reading
MAGS's YAML to find it would couple agentbox to another tool's file format -- and to its schema changing --
for a string the user can state in a word, and would work for MAGS alone while the scan feature is
agent-agnostic. So the project names its own integration branch, whatever put it there. One value in two
places is the cost, and both places are the user's.

agentbox neither creates nor checks out the branch, and says so in the flag's help: a name that does not
exist yet simply has no new commits to report.

**Not security-relevant**, for the same reason `profile` is not: it changes what the scan REPORTS and grants
nothing, so a ceiling preset must not refuse it. The validator is strict about one thing only -- the value
reaches `git log <ref> ^<ref>`, so it must be a ref and nothing else: no leading `-` or `.`, no `..`, no
`//`, no trailing `/` or `.lock`, no spaces or shell metacharacters.


## 4 November 2026 -- the first five dead-enforcement deletions

The backlog's rule was "remove only after a real-use baseline, each with a test proving deadness first".
The baseline arrived with the image restructure: `make test`, `make itest`, both `ab selftest`s and both
live targets green on the host. So the five items with no interlocking went, each confirmed dead by search
and each resting on a test of the LIVE guard rather than on the removal looking safe.

| removed | what it was | the live guard, and its test |
|---|---|---|
| `gate.labels_of` | an inspect-then-read-labels helper | `require_dev`, pinned by `test_named_resources_must_be_the_sessions_dev_stack` |
| `gate.check_binds` | a plural wrapper over `check_bind` | `check_bind` in `check_common_libpod`, pinned by `test_libpod_refusals` (a bind on `/etc`) |
| `gate.self.refused` | a set written on every removal | `verified.discard(oid)` in `remove()` |
| `grantcheck._rel_skips` | a `mask_skip` resolver | H3: the grant scan does not honour `mask_skip` at all, pinned by `test_mask_skip_is_not_an_exemption` |
| `session.podman_access(warn)` | an unread parameter | none needed |

**The one that earned the rule.** `self.refused` was written on every removal and read nowhere, so nothing
rested on it -- and nothing proved what *did*. `tests/unit/test_gate.py:RemovalProtection` is that proof,
written before the deletion: after `remove()`, the fake still answers `inspect` with the dev labels (as
podman would for an object whose delete did not take effect), and the object is refused anyway, through
`decide` as well as through `require_dev`. Mutating `remove()` to stop discarding from `verified` reddens
five tests; before this commit it would have reddened none. Deleting the dead set without that test would
have left the real guard as untested as it was.

**Not touched, and why.** `D-E9` (the network-less `Session` path) is eight interlocked sites across
`session.py`, `runner.py` and `hardening.py`, and removing it forecloses a network-less session for good --
a design decision, not a cleanup. `D-E11` (`SYSCTL_ALLOWED = ()`) stays: it is a deliberate knob that makes
two checks always refuse, not dead code.

### The second four, the same day: D-E1, D-E5, D-E6, D-E8

These were deferred because each was *reached by a test*, which is not the same as being used. Moving each
test onto the live path first is what made them deletable, and in two cases that was the real work.

| removed | why it was dead | what moved first |
|---|---|---|
| `gate.after_start` | `decide`/the handler use `prepare_start` + `after_start_checked` | nothing: its tests had already moved to the live start path (`test_review_step5`, E3/T2) |
| `gate.check_limits(compat=)` | declared, never read | **`check_limits` had no test at all.** `test_gate.Limits` covers all three caps, including podman's `-1`-means-unlimited, which is exactly what a cap exists to stop |
| `gate.pipe_back(watch=)` | never passed: `pipe_build_reply` feeds its own watcher and hands the remainder on | nothing |
| `gate.read_chunked`'s `sock is None` | one caller, always a real socket | nothing: the live path is covered by the `spool_body` chunked tests |
| `gate.rewrite_network(compat=None)` auto-detect | `decide` always passes `compat` | the two test lines that relied on the auto-detect now pass it explicitly |
| `hardening`'s `/dev/null` mask branch | production has used `mask_file` since step 5 | the two tests that reached it drive the real mask file -- which also puts the mask source under the grant check, where `/dev/null` had returned early |

**The two that were worth more than the deletion.** `check_limits` guards the session's memory and pids
caps and had *no test of any kind*; removing an unused parameter is what surfaced that. And `hardening`'s
`/dev/null` branch `return`ed before the "is this source inside a grant?" check, so the tests that used it
were skipping that check without anyone intending to; on the real mask file they do not.

Nine of the eleven dead-enforcement items are now gone.



## 4 November 2026 -- `config.yml` becomes agentbox's own, and the Playwright cache goes

Tim: "I don't like the idea of the user's default, system OMP interfering with agentbox's." Confirming
where each harness loads from turned up that **Claude already has that property and OMP did not**. Claude's
`$HOME` is a fresh tmpfs, `CLAUDE_CONFIG_DIR` points at the per-project state dir, and the host's
`~/.claude` is never mounted (`ab selftest` asserts it is not visible). OMP read six things out of the
host's `~/.omp`, and three of those were real interference, not just coupling:

- `omp-env install` on the host rewrites `~/.omp/plugins`, so the next session silently gets different
  plugins -- which is what made `make omp-live` fail earlier the same day;
- a host OMP upgrade changes which `versions/<v>/` exist;
- **`agent/config.yml` is the host OMP's own config**, so changing the default model of the OMP Tim runs
  himself changed the default model of every agentbox session with it.

Two of the six moved today, the two that needed no new mechanism:

**`config.yml` is now `~/.config/agentbox/omp/config.yml`**, read through `USER_FILES` exactly as
`mcp.json` and `mags-codedev.yaml` always were -- so it is mounted read-only at `~/.omp/agent/config.yml`
when it exists, and absent means OMP starts on its own defaults. **No migration, deliberately:** copying
the host's file in would carry over whatever is in it (including, in principle, a key -- `config.yml` is
exactly where the session notes warn not to put one), and the point of the move is that agentbox's copy is
the only one a session sees. The session names the file and prints the `cp` for anyone who wants what they
had.

**The Playwright cache is gone.** The image carries chromium and OMP's browser tool uses
`PUPPETEER_EXECUTABLE_PATH`, so `~/.omp/.cache/ms-playwright` was a second copy nothing read. The image's
`PLAYWRIGHT_BROWSERS_PATH` went with it: it pointed into `~/.omp`, which is a **tmpfs** in a session, so
leaving it set would have aimed Playwright at an empty directory. **The gate is `make omp-live`'s browser
probe** -- it worked with the cache mounted, and whether it needed it is the one thing this change cannot
prove from a unit test. Reverting is one line in each file.

**`--no-profile` now means "nothing from the host's ~/.omp".** `bin/mags-codedev` used to survive the flag,
on the reasoning that a MAGS wrapper is not an extension. That classification was wrong: it is a wrapper
INTO `repos/mags-codedev`, which the flag does drop, so all it did was leave a broken command behind.
Gated with the plugins, the flag has a property worth stating -- and it is the property Tim asked about, so
it is tested directly (`test_no_profile.test_nothing_at_all_comes_from_the_host_omp`, with a control that
the wrapper IS there with the profile on, so the test cannot pass by nothing being mounted either way).
agentbox's own `config.yml` still arrives under the flag: `--no-profile` turns off the profile and the
plugins, not agentbox's configuration of the agent.

**`bin/mags-codedev` did NOT move out of ~/.omp**, against the plan in the previous message. It is a wrapper *into*
`repos/mags-codedev`, so it only works while `repos` is mounted; moving it alone would break MAGS use now
for no gain, since `repos` is still mounted anyway. It belongs with the plugins/repos/pylibs decision
(TODO.md 1.1). The earlier suggestion -- a pinned pip install of MAGS-CodeDev in the OMP image -- is also
wrong on its own terms: it is a private GitHub dependency, so `pip install git+...` cannot satisfy
`images/*/Containerfile`'s `--require-hashes` rule, and putting one workflow's tool into the image every
OMP session runs is the wrong trade for a parked adapter. Tim's personal layer (`ab image build omp`) is
where that belongs.

**What this leaves.** The only reason a session reads the host's `~/.omp` at all is now the
plugins/repos/pylibs snapshot plus that one wrapper. `test_omp.test_nothing_from_the_host_omp_but_the_plugin_snapshot_and_the_mags_wrapper`
pins it: every mount source under the host home must be `versions/...` or `bin/mags-codedev`, so the next
thing to creep back in fails a test rather than a review.

**Confirmed on the host, 5 November.** `make itest` ran 186 tests, OK -- including the four whose assertions
this change inverted -- and `make omp-live` passed with the browser probe working, which is the gate the
Playwright drop needed: **the cache was not load-bearing.** One caveat worth writing down rather than
forgetting: `make omp-live` does not rebuild the image, so the probe proves the *cache mount* is unnecessary,
while removing `PLAYWRIGHT_BROWSERS_PATH` from `images/omp/Containerfile` is only exercised after
`make omp-image` (and then `ab image build omp`, since the layer is keyed on the harness image ID). An env
var pointing into a tmpfs that nothing populates is the weaker half of the change, but it is unproven until
that rebuild.

**An expected warning in the session log, so nobody chases it.** OMP logs
`Ignoring unreadable user MCP config for server lists ... ~/.omp/agent/mcp.json: JSON Parse error: Unexpected
EOF` on every start where no `mcp.json` was seeded. That is `CODE_FILES` working: agentbox mounts the
zero-byte `omp-empty` read-only over `agent/{.mcp.json,mcp.json,settings.json}` so a repo (or the host) cannot
hand OMP MCP servers to launch. "Ignoring" is the intended outcome; the warning is the cost. Mounting a file
containing `{}` would silence it, and is deliberately not done: zero bytes is the unambiguous "this is masked"
marker the covers tests read (`test -s` on the placeholder, `SECRETS_BYTES=0`), and trading that signal for a
quieter log is the wrong way round.

## 5 November 2026 -- `ab session gc` sweeps personal image layers and profile snapshots

TODO.md's gc backlog item, now closed. `gc_images` filters on `agentbox.role=dev` plus the settings labels, so it could see neither
of the two leftovers agentbox now produces *routinely*:

- **personal image layers.** Every harness rebuild and every `Containerfile` edit is a new
  `localhost/agentbox-<agent>-user:<key>`, and the old tag stays in storage. Today's
  `make omp-image && ab image build omp` made two in a row.
- **profile snapshots.** `<data>/profiles/<agent>/<hash>/` gains a directory per distinct profile content,
  so one per skill edit. Text, but unbounded.

**The rules are not "delete what is old".** Two of the three exist to stop exactly that:

1. **The current layer is never removed, however old it is.** Age is not staleness here: a layer built in
   September that still matches today's harness image ID and `Containerfile` is the one `ab run` uses. The
   key is recomputed from the same `profile.user_image_ref` the session resolves through, so there is one
   definition of "current", not two.
2. **A superseded layer stays for the keep window.** The documented rollback is `podman tag` onto the
   previous layer (4 Nov), and a sweep that took it the moment a rebuild superseded it would remove the
   thing being rolled back to. `image_keep_days` is therefore the rollback window too, and its comment in
   `config.py` now says so -- one knob for everything gc keeps.
3. **`rmi` is never forced**, as in `gc_images`: a layer a container still uses, or one carrying a rollback
   tag of its own, fails to remove, and is reported and kept rather than forced.

**Unknown state is never read as "sweep it".** Without a current key *every* layer looks superseded, which
is the fail-open shape the third audit spent a round closing. So no current key means **nothing is swept
for that agent**: no `Containerfile` in the profile, `podman image inspect` of the harness image failing,
or an inspect doc with no `Id`. A deleted `Containerfile` and an unreadable profile directory are not
distinguishable from here, and `podman rmi` by hand always is.

**Snapshots are not swept at all while any session is alive.** A snapshot is a live session's read-only
mount source, and `session.json` does not record which hash a session took -- `_write_meta` deliberately
runs *before* the profile is loaded, so that a session still in `prepare()` is visible as live. So "which
snapshots are in use" cannot be answered, and the standing lesson is to refuse an unanswerable question
rather than guess at it. `sessions()` raising on an unreadable podman keeps that fail-closed: gc removes
nothing rather than deciding the host is idle. Belt and braces, `profile.snapshot` now touches a snapshot's
mtime when it hands one out again, so the mtime means **last used** rather than first copied, and only
directories shaped like a hash (`^[0-9a-f]{16}$`) are ever removed -- a `.<hash>.<pid>.tmp` another process
is half-way through writing, and anything a person put there, are not this sweep's to touch.

**`make clean` deliberately does NOT sweep user layers**, against the "consider" that backlog item carried. `make clean`
removes test leftovers by the `agentbox-test=1` label; a personal layer is Tim's own build, and a target
whose job is "tidy up after the tests" must not delete it.

**One list of agents.** `adapters.NAMES` replaces four hand-written `("claude", "omp")` tuples in `cli.py`
and the sweep iterates it, because "for each agent" was already asked in five places and an agent missing
from one of them is a silent no-op -- a sweep that skips an agent rather than an error. A test pins the list
against the adapters and against the CLI's own `--agent` choices.

**A mutation harness can lie, and this one did.** Two of nine mutations reported GREEN ("no test catches
this"), and one of those was false: the harness wrote same-size mutations into `agentbox/session.py` within
the same mtime second, so CPython reused the `__pycache__` entry compiled from the *previous* mutation and
the subprocess ran code nobody had written. `(mtime_seconds, size)` is the whole staleness check, and
`None` -> `""` keeps the size identical. The fix is one line -- drop `agentbox/__pycache__` between
mutations, and run them with `PYTHONDONTWRITEBYTECODE=1`. Worth recording because a false GREEN sends you
to write a test that already exists, and the same bug in the other direction (a false RED) would certify a
test that proves nothing. The *other* GREEN was real: the "harness image is gone" test went through the
exception handler, so the `if harness_id else None` branch beside it had no test at all until one was added.

## 5 November 2026 -- the `--format` contract check runs under `make itest`

`tests/manual/podman_formats.sh` was the only thing that could check this class for real -- a `--format`
template is a per-subcommand contract with podman's internals, `index .Labels` being fine on
`image inspect` and refused on `network ls` -- and it ran when somebody remembered. That is how the
rejected `network ls` template lived in the code for a whole build.

It now runs inside `make itest` (`tests/integration/test_podman_formats.py`). The change that makes it
worth running is not the wiring: run by hand the script inspected **whatever the host happened to have**,
so on an idle machine every inspect check SKIPped and it asserted almost nothing. The script now takes
`AB_FMT_NET` / `AB_FMT_CTR` / `AB_FMT_IMG`, and the itest creates an `abt-<run>` network, starts a
container **on** that network (so `{{json .NetworkSettings.Networks}}` is checked against a populated
value, which is what agentbox reads it for) and points the image checks at `busybox:1.36`. Every check
therefore has a target, and the itest asserts `skip=0`: under `itest` a skip means a target it was handed
could not be inspected, not that the host was idle.

**With a control, because `returncode == 0` is also what a gutted script returns.**
`tests/integration/fmtrefuser.sh` is a stand-in podman that refuses every `--format`; the second test
runs the script against it and requires a non-zero exit and the "podman rejected:" report. The unit suite
pins the other direction: every `--format` literal in `agentbox/` must appear in the script, the script
may only issue read-only subcommands (Tim runs it on a host with live services), and now also that the
itest exists and passes all three `AB_FMT_*` variables -- deleting that one file would quietly make the
script manual again.

Still read-only by construction: the script lists and inspects, and the objects it is pointed at are the
test's own, labelled and removed by the harness.

## 5 November 2026 -- D-E9: there is one kind of session

Tim: "Remove it." The backlog carried this as a **decision, not a cleanup**, because removing it forecloses
a network-less session for good, and because it was eight interlocked sites rather than a local deletion.

What was there: `make_session` always returned `NetSession`, so the base `Session` was never instantiated
and its whole half had never run -- `network_args` returning `--network=none`, `egress = "none"`,
`start_infra` as a no-op, the `pin_args` stub, `add_network_cases` -> `runner.network_none_cases`'s "only
loopback" check, the two `isinstance(self, NetSession)` tests, and `hardening.audit`'s `--network=none`
allowance.

**The argument for removing it rather than keeping it as an option.** Unreachable code is not a feature,
it is a claim. That path had never executed, so a session with no network at all would not have worked if
anyone had asked for it -- and they would have found that out at the worst moment. Nothing in the deferred
list wants it: `analysis-offline` runs `locked` egress **through the proxy**, which is a different thing.
Rebuilding it deliberately, with tests, costs less than carrying eight untested sites through every
refactor of `session.py`.

**It is now one class.** `NetSession`'s body moved into `Session`, the base's five overridden stubs went,
`SQUID_READY` moved above the class, and the merged `teardown` calls the module-level `teardown` directly
(there is no `super()` left to call). `make_session` stays, since every caller goes through it, but its
docstring now says it is not a choice of class.

**One change here is a tightening worth naming.** `hardening.audit` accepted `--network=none` on the agent
container, for the base session that had no network. It is refused now: the agent container's network must
be one of the session's. `--network=none` is *tighter* than a session network, so this is not a security
gain -- it is an invariant. The session network is where the proxy and the gate live, and an agent
container that arrived with any other network value was built by a route nobody intended. Three spellings
are tested (`none`, the egress network, a plain `bridge`), and the mutation that restores the old escape
goes red.

`agentbox/selftest/runner.py` loses `network_none_cases`; the remaining `network_cases` already asserts
"only loopback and the session network". Two tests were pointed at the one class (`test_projectlock`
patched `NetSession.run_captured`, `test_failopen` subclassed it) and `test_egress.NetSessionTest` became
`SessionNetworkTest` -- renames, not weakenings.

1075 unit tests, 0 failures, 0 errors, 0 ResourceWarnings; three mutations red (the `--network=none`
escape restored, `egress` back to `"none"`, the dev tier forced off).

## 5 November 2026 -- `ab profile install`: the format, and the four questions answered

Tim: "Build it. I have no need for ~/.omp and won't miss anything. I have already moved ~/.omp so we can
start testing cleanly." (Moving it breaks nothing: `provisioned_targets` skips links that are not there, so
a session warns and runs without extensions.) This entry records the answers; the first commit is the file
format and its validator.

**1. The installed tree lives in `~/.config/agentbox/omp/plugins/`**, beside `config.yml` and `mcp.json` --
one place, which is what Tim asked for when `config.yml` moved. Written only by `ab profile install`,
mounted read-only in sessions. The alternative was a content-keyed directory under `<data>/profiles/`,
which would have given staleness detection for free; a **lockfile** beside the tree gives the same thing
more legibly, because it can also record the OMP version the plugins were built against. That is the drift
this whole item exists to end: plugins installed against the host's omp-env OMP, meeting the OMP the image
pins (`pi-statusline`'s `stripTerminalSequences`, 4 Nov).

**2. The install gets one hardened container behind the session proxy**, with `packages` egress -- not a
synthesised project. It reuses the audited pieces (`net_create_args`, `proxy_run_args`, `squid_conf`,
`hardening.fixed_flags`) with only the install tree mounted read-write, no grants, no podman socket.
Synthesising a project to satisfy the session machinery would mean a lock, a scan and a backup for
something that is not a project.

**3. Pinning, revised against the real manifest.** The plan said "refuse anything unpinned". Tim's
`omp-env/manifest.json` has five npm entries at exact versions and four git repos at `ref: main`, four of
which are his own. So: **npm must be exact** (a range or `latest` resolves to different code on different
days, and the manifest has the number), **git may name a branch**, and the **lockfile records the commit it
resolved to**, with `ab profile install --locked` reproducing that tree. A branch in the input plus a
commit in the lockfile is the npm/cargo bargain; refusing branches would have made the tool useless for
four of nine entries, which is how a rule gets worked around instead of followed.

**4. `omp_mounts` moves to the new tree in its own commit, after the installer works.** Most of that
whitelist (`_plain`, `_version_dir`, `provisioned_targets`, `referenced_versions`) exists *because*
`~/.omp` is a directory agentbox does not control. Owning the tree retires most of it and keeps the three
rules that still earn their place: no symlink leaving the tree, no credential files, read-only mount.

**`plugins.toml` is a validator, not a loop over a TOML file.** Every string becomes argv in a container
with network (`npm install <name>@<version>`, `git clone <url>`, `git checkout <ref>`) and several become
directory names in a tree every OMP session mounts. So: npm names and exact versions by regex; https only,
with no credentials in the URL (a credential never enters a sandbox, and this one would sit in the profile);
refs checked against git's own rule (`..`, `@{`, a `.lock` suffix) as well as a leading `-`, which git
would read as an option; `extension_dir` and git names may not leave the tree; `node_modules` is reserved,
because that is where the npm entries land in the same tree. **An unknown key is an error, not an ignored
line** -- a dropped `verison` is an entry with no version at all, which is the exact failure this file
exists to prevent. Nine mutations red, one per rule.

**No `pylibs`.** omp-env produced one, but the manifest names no python dependency, so the installer does
not invent a source for it. If a plugin needs python libraries that becomes a `[[pylib]]` section with
pinned, hashed requirements -- the rule `images/*/Containerfile` already enforces for pip.

**And the manifest settled the MAGS question.** `mags-codedev` is in `gitRepos` with
`extensionDir: mags-codedev-extension`: MAGS **ships an OMP extension**, so "part of OMP" is not a
convenience, it is how the thing is built. It is a git entry in the template, and dropping that entry is
how it stays out of sessions. One correction to what I said on 4 Nov: I called it a *private* GitHub
dependency. The manifest shows a plain public `https://github.com/TimothyStephens/MAGS-CodeDev.git`. The
conclusion stands on different ground -- one workflow's tool does not belong in the image every OMP session
runs, and a `ref: main` install baked into an image is unreproducible -- but "private" was wrong.

## 5 November 2026 (later) -- `plugins.toml` is the profile's format, and agentbox was wrong about it

Tim: "should it not go in `~/repos/agentbox-profile-omp/plugins.toml`?" -- and that file **already exists,
with a schema**, which is not the one I had just built. Two corrections, the second the substantive one.

**Where it lives.** The profile repo owns it; `~/.config/agentbox/omp/profile/plugins.toml` is the
deployed copy. "Copy the example into the live profile" was the wrong instruction: the live profile is
deployed from the repo, so an edit there would be overwritten, and the version-controlled declaration is
the point ("what the agent was taught has a history").

**The schema.** I had modelled `plugins.toml` on omp-env's `manifest.json` -- `[[npm]]` entries and
`[[git]]` clones -- because that is what the host had. The profile declares **OMP marketplace plugins**:

```toml
[[plugin]]
id = "egm@egm"
marketplace = "egm"                       # must equal the part of `id` after "@"
source = "google/elephant-goldfish-model" # as `/marketplace add` takes it
ref = "464db031e7dd1b9a79803ac8ea45f55c7c20c5bc"
```

That is a different mechanism, not a different spelling: a marketplace catalog
(`.omp-plugin/marketplace.json`, or `.claude-plugin/marketplace.json` as the Claude-compatible fallback)
versus an npm install or a git clone. The lesson is the plain one: **the profile is the spec for what the
profile declares.** agentbox validates and installs; it does not get to choose the format. omp-env's
manifest was the previous generation's input, and reading it as the requirement produced a format nobody
had asked for.

**All three arrival paths, because the profile asked for exactly that.** Its own comment says an OMP
extension can arrive as a marketplace plugin, as "an npm package declaring `omp.extensions`", or through
`omp plugin link` of a local checkout -- that "only the first is expressible in this file today", and that
adding the others "is an `ab` change, not a profile change". So `plugins.toml` now has three sections:
`[[plugin]]` (the profile's, unchanged), `[[npm]]` (name + exact version) and `[[repo]]` (url + sha +
`extension_dir`, linked with `omp plugin link`). The five npm plugins and four git repos in omp-env's
manifest are expressible again, and so is MAGS -- as a `[[repo]]`, which is how omp-env had it
(`extensionDir: mags-codedev-extension`).

**`ref` is a 40-character sha everywhere, which reverses my own revision from an hour earlier.** I had
decided git entries could name a branch, with the lockfile recording the commit, on the grounds that four
of Tim's repos are tracked on `main`. The profile's file already answered this, with the better reason:
*"Never a branch or tag: marketplace catalogs are mutable and an unpinned install is not reproducible."*
That reason does not stop at marketplaces -- a branch would make the tree a session mounts depend on when
it happened to be installed -- so it applies to `[[repo]]` too. "A sha is a nuisance to look up" is a job
for `ab profile install --resolve`, not a looser file. The three `ref`-not-a-sha mutations go red, and
an abbreviated sha is refused as well: it is ambiguous by design.

Also pinned, because they are OMP's rules and the error should name the entry rather than arrive from the
installer: `id` must be `<name>@<marketplace>` and agree with `marketplace` (one name said twice; a
mismatch installs something other than what is declared); names are ASCII letters, digits, hyphens and
dots, starting and ending with a letter or digit, at most 64 characters, the whole `id` at most 128.

1109 unit tests, 0 failures, 0 errors, 0 ResourceWarnings; 14 mutations red, one per rule.

**Still needed before the installer can be written: OMP's non-interactive install surface.** The profile
describes `/marketplace add <source>` -- a slash command *inside* OMP -- and `omp plugin link` for a local
checkout. What the installer needs is the command-line form of "add this marketplace at this commit, then
install this plugin id", and guessing it would mean writing an installer that runs the wrong commands.
`omp plugin --help` and `omp marketplace --help` from inside a session, or the vendored
`reference/omp/marketplace.md`, settle it.

## 5 November 2026 (later still) -- the eight entries, and why three npm pins moved

Tim's list: `pi-statusline`, `pi-context-prune`, `pi-lens`, `pi-rules`, `mags-codedev`,
`pi-session-stats`, `pi-content-audit`, and "I dont think pi-nvim-bridge is needed". With the profile's
existing EGM entry that is **eight**: one marketplace plugin, four npm packages, three checkouts.
`docs/examples/plugins.toml` was the worked file handed to Tim; it went once he had copied the entries
into the profile repo (5 Nov), and the eight entries now live inline in `tests/unit/test_plugins.py` so
the real-world file is still parsed by a test -- "which entries" is a decision, and a silent
re-appearance should fail a test rather than a session.

**The three repo refs were resolved here**, `git ls-remote <url> main` from the sandbox (egress `packages`
reaches GitHub, and git honours the proxy variables), so they are real shas rather than placeholders.
Resolving a ref is a read; it needs no credential and changes nothing.

**Three npm pins moved forward, deliberately, and this is the judgement call to overrule if you disagree.**
omp-env pinned `@narumitw/pi-statusline 0.38.0`, `pi-context-prune 1.2.0`, `pi-lens 3.8.73`; the registry's
current versions are `0.50.4`, `2.2.0`, `4.4.9` (`pi-rules 0.1.1` is unchanged). The usual rule is "pin
what you tested", which would mean omp-env's numbers -- but those were installed against OMP **18.1.11**
while the image pins **18.13.3**, and the one failure actually observed from that drift was
`pi-statusline`'s `stripTerminalSequences` (4 Nov). An old plugin against a newer OMP is the combination
known to be broken here, so the old pins are the ones with evidence against them. omp-env's numbers are in
the file's comments; going back is one edit each, and `make omp-live` is what settles it.

**Two entries are deliberately absent, both named in the file so their absence is a statement:**
`@isac322/pi-codegraph` (omp-env had 0.3.1, current 0.5.2) was not in Tim's list, and `pi-nvim-bridge` is
not wanted. Each is one entry to add back.

**What this does not settle.** Whether `omp plugin install` takes an npm package name as a target the way
`omp plugin link` takes a path, and whether the marketplace add can be pinned to a commit at all. The
`plugin --help` output says `TARGETS   Packages, paths, or plugin names`, which is suggestive of exactly
the three kinds -- but suggestive is not a specification, and `make omp-plugin-probe` is what answers it.

## 5 November 2026 -- what the plugin probe found: the marketplace cannot be pinned

`make omp-plugin-probe`, against the image's own OMP (18.13.3, matching the Makefile pin). Four findings,
the first of which changes the installer's design.

**1. `omp plugin marketplace add` cannot be pinned to a commit.** All three spellings were refused:

```
$ omp plugin marketplace add google/elephant-goldfish-model@464db0...
✘ Unrecognized source format. Did you mean './google/elephant-goldfish-model@464db0...' (local)
  or 'owner/repo' (GitHub)?
$ omp plugin marketplace add google/elephant-goldfish-model --ref 464db0...
error: Unknown option '--ref'.
```

So the profile's `ref` is something **agentbox** has to honour, not something it can pass through. The
refusal names the way: a **local path is a valid marketplace source**. So the installer clones the catalog
itself, checks out the declared sha, and runs `omp plugin marketplace add <path to that clone>`. Pinning
becomes agentbox's job, which is the right place for it -- the profile declares a sha and agentbox
guarantees it, instead of hoping a `git clone` inside OMP lands on the same commit. (The alternative,
adding it unpinned and then `git checkout` inside OMP's cache, is worse on two counts: it depends on
OMP's cache layout, and that clone is **shallow** -- `.git/shallow` is in the tree -- so the declared sha
may not even be present.)

**2. The install tree is `~/.omp/plugins/`, with a sibling registry file.** From `plugin list --json` and
`plugin doctor --json`:

```
~/.omp/plugins/cache/marketplaces/<name>/      the catalog, as a shallow git clone
~/.omp/plugins/cache/plugins/<id>___<version>/  the installed plugin   (egm___egm___0.1.0)
~/.omp/plugins/node_modules/                    doctor: "Found"
~/.omp/plugins/package.json                     doctor: "Not created yet"
~/.omp/marketplaces.json                        which marketplaces are configured
```

That is the tree agentbox owns and mounts read-only, and it is **two mounts, not one**: the directory and
`marketplaces.json` beside it. A session's `~/.omp` is a tmpfs, so nothing persists there by accident --
which is also why the probe could install for real without touching the host.

**3. `plugin list --json` tracks two kinds, `npm` and `marketplace`**, which lines up with the three
arrival paths (`link` presumably reports as one of the two). `doctor` naming `node_modules` and
`package.json` says the npm kind installs into the same tree.

**4. `--json` is not honoured everywhere.** `plugin install --json` printed `✔ Installed egm from egm
(0.1.0)` -- human text, not JSON -- while `install --dry-run --json`, `list --json` and `doctor --json`
all gave JSON. So the installer reads the **state** (`plugin list --json`) to decide what happened, rather
than parsing what the install printed. Also: `omp plugin <action> --help` prints the same generic help for
every action, so there is no per-action documentation to lean on; behaviour comes from running it.

**Still open, hence a second probe round:** whether `omp plugin install <pkg>@<version>` takes an npm
package, what `omp plugin link <path>` reports and where it puts things, whether the pinned-local-clone
marketplace route actually installs, and -- the one that decides whether this design works at all --
**whether OMP tolerates a read-only `~/.omp/plugins`**. `doctor` says `package.json` is "Not created yet",
which is OMP announcing an intention to write there.

**An unrelated thing the probe turned up, worth checking before it surprises someone.** `node --version`
in the session printed **v22.23.4**, where the image is built on `node:26-bookworm-slim` and
`ab image build claude` reported node 26.13.0 on the same host. [likely] `PATH` puts `/root/.bun/bin`
ahead of `/usr/local/bin` and Bun ships a `node` shim that reports the Node version it emulates. If so,
plugins in an OMP session run under Bun-as-node-22 and not the image's node 26, which would make the
`NODE_MAJOR` move invisible where it matters most. Round 2 asks `which -a node` and friends.

## 5 November 2026 -- probe round 2: the installer's shape, and a node that was not what the tag said

Five answers, two of which change what gets built. (Round 1 is the entry above.)

**1. `node` in a session is REAL node 22, not a Bun shim -- so the image is wrong.** `which -a node` gives
one answer, `/usr/local/bin/node`, it is not a symlink, `/root/.bun/bin` holds only `bun`, and
`/usr/local/bin/node --version` is **v22.23.4**. So my "[likely] Bun's node shim" guess was wrong: the OMP
image genuinely carries node 22, while `NODE_MAJOR := 26`, `OS_BASE_TAG` says `node:26-bookworm-slim`, and
`ab image build claude` reported 26.13.0 on the same host.

[likely] the cause is the **digest overriding the tag**: `OS_BASE` is `$(OS_BASE_TAG)@$(OS_BASE_DIGEST)`,
and podman resolves the digest and ignores the tag, so a digest looked up while `NODE_MAJOR` was still 22
builds node 22 under a name that says 26. `make base-image` *printed* `node --version` and nothing compared
it, which is the same class as omp-env's never-applied `ARG OMP_VERSION`: **a printed version is not a
check.** Fixed where it belongs, in the build: `ARG NODE_MAJOR` after the FROM, the toolchain step now
refuses unless `node --version` matches it (and refuses an empty `NODE_MAJOR`, so an unpassed arg cannot
read as "fine"), the error names the re-pin commands, and the major goes on the image as
`agentbox.node-major` so a stale image can be told apart. Five mutations red. The host needs
`make base-image` (with a digest for node 26, or none) and then both agent images; the build will now
refuse the mismatch instead of shipping it.

**2. The npm kind works, and it is Bun that installs it.** `omp plugin install pi-rules@0.1.1` landed in
`~/.omp/plugins/node_modules/pi-rules`, wrote `~/.omp/plugins/package.json`
(`{"name":"omp-plugins","private":true,"dependencies":{"pi-rules":"0.1.1"}}`) and a **`bun.lock`** -- which
is why Bun is in the image. `plugin list --json` then reports the package with its `manifest.extensions`
and `manifest.skills`. Note the size: the dependency closure it pulled includes OMP's own
`@earendil-works/pi-*`, `@aws-sdk/*`, `@google/genai` and the rest, so the installed tree is large, not a
handful of files.

**3. `omp plugin link <path>` reports as an npm plugin.** Linking the pi-session-stats checkout gave
`path: ~/.omp/plugins/node_modules/pi-session-stats` and it appears in `plugin list --json` under `npm`.
So a `[[repo]]` entry is: clone at the declared sha, then `omp plugin link <clone>` -- and the clone has to
live **inside the tree agentbox owns**, because that path is recorded and followed later.

**4. The pinned-marketplace route works, and the catalog is COPIED rather than cloned.**
`omp plugin marketplace add /tmp/ab-probe-egm` was accepted, `marketplaces.json` recorded
`"sourceType": "local", "sourceUri": "/tmp/ab-probe-egm"`, and `omp plugin install egm@egm` installed from
it. The cache directory is not a git repository at all (`git -C ... log` says "not a git repository"), so
for a local source OMP copies the catalog -- meaning **the commit agentbox checked out is exactly what is
in the cache**, which is the property the whole pinning design needed.

**5. The consequence that shapes the installer: install AT THE PATH A SESSION WILL SEE.** The tree records
absolute paths all over -- `installPath`, `catalogPath`, `sourceUri`, the `node_modules` entries -- so the
install has to happen with the tree mounted where a session mounts it (`~/.omp/plugins`), not at some
host path that is correct only on the host. That settles a question the design had open: the install
container mounts the host-owned tree **at `/home/<user>/.omp/plugins`**, and the catalog clones live inside
that tree so their recorded `sourceUri` is valid in a session too.

**What is still not settled, and the chmod test could not settle it.** Whether OMP tolerates a read-only
`~/.omp/plugins`. `chmod -R a-w` then `plugin list`/`doctor` succeeded, but that proves little: the
session's uid may bypass the mode bits, and the `find` that was meant to show writes used
`marketplaces.json` as its reference point -- which the step-4 install had just rewritten, so the files it
listed (`installed_plugins.json`, `omp-plugins.lock.json`, the `cache/plugins/...` tree) were from the
install, not from step 5. **A badly chosen reference point produced output that looked like an answer.**
The real test is an actual read-only bind mount, and it belongs in the installer's itest -- where it is
also worth knowing that `installed_plugins.json` and `omp-plugins.lock.json` exist, because those two are
state OMP writes *inside* the tree and may need a writable overlay even when the rest is read-only.

## 5 November 2026 -- `ab profile install`: one container, the tree where a session sees it

The installer, built on what the two probe rounds established. `~/.omp` stops being an input the moment
`omp_mounts` moves onto this tree (next commit); this one makes the tree.

**It is not a session, and it does not pretend to be one.** The profile is not a grant, so there is no
project, no lock, no scan, no backup, no gate and no sockguard -- just one hardened container. What it
*does* share is the part that matters: `session.net_create_argv` and `session.proxy_run_argv` are now
module-level and used by both, so the sealed pair of networks (`isolate=strict`, `--internal`) and the
proxy's posture have **one definition**. A copy of those two argv shapes in the installer would have been
a copy of the network isolation, which is exactly the kind of drift that is invisible until it matters.

**`packages` egress with no model-host rule.** `egress.squid_conf` now takes an empty `model_host` and
leaves the `localmodel` acl and its allow line out. The single private address a session may reach is an
exception made *for* the local model server; an install fetches packages and has no business reaching a
model API, and the honest way to say that is to omit the rule rather than point it at something harmless.
Ordering is tested as well as absence: `deny private` must still be the first rule, so dropping an allow
cannot leave a gap above it.

**The tree is mounted at `~/.omp/plugins`, which is where a SESSION mounts it.** This is the probe finding
that shaped everything: OMP records absolute paths (`installPath`, `catalogPath`, `sourceUri`, the
`node_modules` entries), so an install at a host path would write paths that resolve to nothing in a
session -- and look perfectly fine from the host. One mount, read-write, and nothing else; no socket, no
grant, no volume.

**Pinning is agentbox's job, in three lines per catalog.** `omp plugin marketplace add` cannot take a
commit, so the script clones the source, checks out the declared sha, **verifies it**
(`git rev-parse HEAD | grep -Fxq <sha>`) and only then adds that path. The verify line is what makes the
lockfile's claim true rather than hopeful: a clone that resolved something else would otherwise pass
silently. Clones live inside the tree (`<tree>/.agentbox/sources/<name>`) so their recorded paths are
valid in a session too, and the whole script is `set -eu` with every interpolated value shell-quoted --
belt and braces over `plugins.py`'s refusals, which is why a `ref` cannot become a git option.

**What happened is read from state, not from output.** `plugin install --json` prints human text, so the
script ends with `omp plugin list --json` into `<tree>/.agentbox/state.json`, and the lockfile is built
from that. An install that reported nothing is an error, not an empty lockfile: the tree cannot be trusted
if nothing recorded what is in it.

**The tree is replaced, not updated.** OMP's `package.json`, `bun.lock` and `installed_plugins.json` are
cumulative, so installing into a tree that already holds plugins would leave the removed ones installed
and make the lockfile a description of something else. An install means "make the tree be what the file
says". A symlink in place of the tree is refused rather than followed, because this function deletes.

**The lockfile (`<tree>/.agentbox/install.json`) lives with the tree**, because it describes the tree: the
declaration, what OMP reported, the profile hash, and the image it was built against -- id,
`agentbox.cli-version` and `agentbox.node-major`. That last part is the whole point of the exercise: the
drift this item exists to end was plugins installed against one OMP and loaded by another, and a tree can
now say which OMP and which node it was built for.

**Teardown on every path**, in a `finally`: an install leaves no container, no proxy and no networks. It is
named and labelled like everything else agentbox makes (`<prefix>install-<agent>`, project label
`(install)`, which no registry name can collide with), so `make clean` and the leftover checks see it.

Ten mutations red, including the four that matter: the sha checkout removed, the marketplace added by
shorthand instead of the pinned clone, the tree mounted at a host path, and the hardening audit skipped.
One of them was GREEN on the first attempt because the mutation was badly built -- `if False else
hardening.audit(...)` still calls audit -- which is the same lesson as before: **mutate the subject, and
check that the mutation is actually a mutation.**

**A fake-podman fix came out of this.** `run` consumed stdin unconditionally, where real podman only does
for `--interactive`. The installer's container is not interactive, so one unit test blocked on a pipe
nobody was writing to for its full 120-second timeout and then failed with a timeout message instead of
its actual assertion. The fake now matches podman.

**Not yet done, deliberately, and each its own commit:** sessions mounting this tree (`omp_mounts`), the
staleness warning when the lockfile's image does not match the one a session runs, and the itest -- which
is where the one open question gets answered: **does OMP tolerate a read-only `~/.omp/plugins`?** The
chmod stand-in proved nothing (decisions.md, round 2), and `installed_plugins.json` and
`omp-plugins.lock.json` are state OMP writes inside the tree, so a writable overlay for those two is the
fallback if it does not.

## 5 November 2026 -- the first real install: `~/.omp` has to be the container user's own tmpfs

`ab profile install omp` on the host, first run:

```
✘ Failed to add marketplace: Error: EACCES: permission denied, open '/home/vmuser/.omp/marketplaces.json.tmp'
```

My bug, and an obvious one in hindsight. The installer mounted the tree at `~/.omp/plugins` and gave
`$HOME` a tmpfs -- so **podman created `~/.omp` itself**, as the mount point for the tree beneath it,
owned by root inside that tmpfs. The container runs as the host uid under `--userns=keep-id`, so OMP's
first write outside the tree failed. The OMP *adapter* has always done this correctly for sessions
(`SessionSetup(mount_root=C_OMP, tmpfs=[C_OMP])`); the installer is the second place that needs it and did
not have it.

Fixed by giving `~/.omp` its own tmpfs with `mode=0700,U` -- `U` chowning it to the container user -- and
adding it to the `tmpfs_dirs` the audit allows. That is also the right shape for what it holds: everything
OMP writes outside the tree (`marketplaces.json`, `agent.db`, logs, sessions) lands there and goes with
the container, and the one piece that has to survive is copied into the tree by the script. The `.tmp`
suffix in the error is worth keeping in mind too -- it confirms OMP writes that file by rename, which is
why it is copied out at the end rather than bind-mounted. Two mutations red (the tmpfs dropped; the tmpfs
not chowned).

**The other thing the run showed, which is not a bug:** the dry run reported "1 plugin", not the eight
entries. The installer reads `settings.profile_src(agent)` -- the **deployed** profile at
`~/.config/agentbox/omp/profile/plugins.toml` -- and Tim had copied the entries into the profile *repo*,
which is the source the deployed copy comes from. So the installer was right and the file it read was the
old one. Worth writing down because it is the same distinction as everywhere else in the profile
mechanism: the repo is what you edit and review, the deployed profile is what a session (and now an
install) actually reads.

## 6 November 2026 -- `~/.omp` stops being an input

The commit the whole `ab profile install` item was for. A session's plugins now come from the tree
agentbox builds, mounted read-only, and **no code path reads a host OMP install at all.**

**Two mounts replace a whitelist.** `plugin_mounts` returns `<config>/omp/plugins` at `~/.omp/plugins` and
that tree's `.agentbox/marketplaces.json` at `~/.omp/marketplaces.json`, both read-only. What went with
the old one: `PROVISIONED`, `provisioned_targets`, `referenced_versions`, `_version_of`, `_version_dir`,
`_plain`, `check_no_credentials`, `CREDENTIAL_FILES`, `URL_CREDENTIALS`, `VERSION_REF`, `READONLY_FILES`
and the mid-start `unchanged()` recheck -- about 160 lines, and **every one of them existed because
`~/.omp` was a directory agentbox did not control**: a link that had to resolve to
`versions/<v>/<name>` and nothing else, a `pylibs -> .` that would have mounted the whole of `~/.omp`
(keys included), a version directory swapped while a session was starting, a credential file with a second
hard link, a repo with credentials in a remote URL. agentbox builds this tree and replaces it whole, so
the questions do not arise. The deleted tests are the honest measure of that, and the replacement tests
say so where a reader will find them.

**`pylibs` is gone, and so is `PYTHONPATH`.** It was an omp-env directory of python libraries for plugins;
nothing declares one (`plugins.toml` has no `[[pylib]]` section, deliberately), so setting `PYTHONPATH`
into a path that does not exist would be a leftover pretending to be a feature. It comes back as a pinned,
hashed section if a plugin ever needs it.

**`bin/mags-codedev` is gone with it.** MAGS arrives as a `[[repo]]` entry now -- an OMP extension, which
is what it is -- so the wrapper into `repos/mags-codedev` has nothing to wrap. It was already dead in
practice: Tim moved `~/.omp` aside on 5 Nov, so sessions had been getting nothing there for a day. If the
`mags-codedev` **CLI** turns out to be wanted inside a session, the checkout is in the tree
(`.agentbox/sources/mags-codedev`) and the answer is a small feature, not a resurrection of this one.

**A removed setting reports instead of refusing.** `omp_home` is out of `DEFAULTS` and into a new
`config.RETIRED` map, so an `agentbox.toml` that still sets it prints what replaced it and carries on.
Refusing to start would punish exactly the person who was using the feature we removed; ignoring the line
silently would leave them believing it still does something. The behaviour is tested both ways -- a
retired key loads and warns, an unknown key still raises, because that is a typo and not a retirement.

**Staleness, in three questions a session can answer.** `installer.staleness` reports: a tree with no
readable lockfile; a tree built against a different agent CLI version or node major than the image this
session runs; and a `plugins.toml` that has changed since the install. The second is the drift this whole
item existed to end. The third compares the **declaration**, entry by entry, rather than the profile hash
-- editing a skill changes the hash and has nothing to do with plugins, and a warning that cries wolf is
one nobody reads. Each question is answered only when it can be: unreadable labels produce silence, not a
guess, because this reports and decides nothing.

**`Session.image_labels()` is deliberately not cached.** It is read twice per session; a cache would save
one `podman image inspect` and cost the ability to ask twice and get the truth twice -- which is what a
test walking three image states on one session object does, and what a cache quietly breaks.

**The itests changed shape, not depth.** `tests/ompfake.py` builds an installed tree instead of a fake
`~/.omp` (node_modules, a marketplace cache, OMP's own `package.json`/`bun.lock`/`installed_plugins.json`,
and `.agentbox/`), and every itest that used to write `omp_home` into a temp `agentbox.toml` now just
builds a tree in the config dir it already owns -- there is nothing to point anywhere. Two of them needed
care rather than a sed: `test_review_1001` and `test_step3_omp` created `<cfg>/omp` with a bare
`os.makedirs` *after* the fake had already created `<cfg>/omp/plugins`, which would have been a
`FileExistsError` in `setUpModule` and a whole module erroring out. Found by reading, like the four last
time.

**And the question this feature left open is now a test.** `test_step3_omp` writes to the tree, to
`node_modules`, to `.agentbox/` and to `marketplaces.json` from inside a session and requires every one to
fail -- a real read-only bind mount, which is the only thing that can answer it (a `chmod` stand-in
cannot: a uid may bypass the mode bits). It then runs `omp plugin list --json` and `omp plugin doctor
--json` against the read-only tree and requires both to work, because `doctor` had reported
`package.json` as "Not created yet", which was OMP announcing an intention to write there. If OMP turns
out to insist, the fallback is a writable tmpfs over `installed_plugins.json` and `omp-plugins.lock.json`
-- but that is a prediction, and `make itest` is what settles it.

**`make omp-live` keeps its one unique property on purpose.** It is the only check that proves a plugin
actually loads, and it used to get the real plugins for free because `omp_home` defaulted to `~/.omp`. It
now links Tim's real installed tree into its temporary config dir with `cp -al` -- hard links, because the
tree is node_modules-sized, and the session mounts it read-only so nothing can reach the real files
through them. Without a tree it says so and carries on, rather than quietly testing OMP with no plugins.

1150 unit tests, 0 failures, 0 errors, 0 ResourceWarnings; 85/85 guard checks. Eight mutations red,
including the four that matter: the tree mounted read-write, a symlinked tree followed, `--no-profile`
ignoring the tree, and staleness never reporting a mismatch. One was GREEN first time -- the retired-setting
test asserted the map contained the key rather than that an old `agentbox.toml` still loads, which is the
assertion-shaped-hole version of the same lesson as yesterday.

## 6 November 2026 -- the gates passed, and OMP tolerates a read-only tree

`make itest` and `make omp-live` both green on the host, which settles the question that had been open
since the probe and could have forced a redesign: **OMP tolerates a read-only `~/.omp/plugins`.**
`test_step3_omp` writes to the tree, to `node_modules`, to `.agentbox/` and to `marketplaces.json` from
inside a session and requires every one to fail; `omp plugin list --json` and `omp plugin doctor --json`
then run against that read-only tree and must succeed. Both held. So `doctor` reporting `package.json` as
"Not created yet" was a statement about an absent file, not an intention to write one, and the writable
overlay for `installed_plugins.json` and `omp-plugins.lock.json` is not needed. A prediction that turned
out to be unnecessary is still worth having made: it named what would have broken and how it would have
been fixed.

`make omp-live` passing also means the real tree -- hard-linked into a temporary config dir -- mounted
read-only and OMP ran a full turn against it. **What it does not prove is that a particular plugin
loaded.** omp-live asserts the model answers, the browser tool works and the debugger attaches; nothing in
it says "EGM's commands are available". That is the one thing still taken on trust, and the honest way to
close it is an omp-live probe that asks OMP for its plugin list and requires the declared ones to be in
it. Noted rather than written, because the declaration currently has one entry and Tim has not deployed
the eight-entry file yet.

**Two promises in my own documentation were removed rather than left to rot.** `plugins.py` referred to
`ab profile install --resolve` and `--locked` as though they existed. `--locked` should never exist: with
every `ref` already a sha, **the declaration is the lock**, and re-running the install reproduces the
tree -- the lockfile the install writes is a receipt (what OMP reported, which image it was built
against), not an input. `--resolve` is worth having and is on the backlog (TODO 2.1) with its shape
written down: one line per entry, `declared -> current`, in the same hardened container, no clone needed.

## 9 November 2026 -- Claude Code plugins: the profile declares, `ab profile install claude` pins, the session declares in settings

**What failed.** `./build.sh install` in `agentbox-profile-claude` ran `ab profile install claude` and got
`plugins.toml: [[plugin]] #1: unknown key(s) name (allowed: id, marketplace, ref, source)`. The Claude
profile's `plugins.toml` (3 Nov) and agentbox's `plugins.py` (5 Nov) had been written apart: the profile
said `name = "egm@egm"` and put the GitHub shorthand in `marketplace`; agentbox's format, taken from the
OMP profile, says `id`, `marketplace` (the catalog's own name), `source`, `ref`. And `installer.py` only
knew how to install for OMP: `omp plugin ...` commands, a tree at `~/.omp/plugins`.

**How Claude Code loads a plugin, from a probe in a session** (throwaway `CLAUDE_CONFIG_DIR`s under
/tmp, Claude Code 2.1.318):

- `claude plugin marketplace add <dir>` then `claude plugin install egm@egm` writes
  `plugins/known_marketplaces.json`, `plugins/installed_plugins.json` and, in user `settings.json`,
  `extraKnownMarketplaces` (source `directory`, that path) and `enabledPlugins`.
- **`settings.json` alone does it.** A fresh config dir holding only those two keys registered the
  marketplace and installed the plugin at the first interactive start (the `-p` run needed a token to
  get that far; before login the marketplace was registered and the plugin was not).
- **A directory marketplace is read in place.** `plugin list` says `Read from: <the directory>`; no copy
  under `plugins/cache` is made on the settings-driven path (the CLI install path does copy). The
  directory's git HEAD is recorded as `gitCommitSha`. Two consecutive starts against a directory with
  all write bits removed loaded the plugin and touched nothing in it.
- **A `github` or `git` source in `extraKnownMarketplaces`, with or without a `ref`, was not registered**
  in the `-p` runs, token or no token. Whether that is "remote sources are added asynchronously and the
  one-turn run exited first" or "not honoured from user settings" is not settled and does not need to
  be: the pin has to be agentbox's either way, which is what the 5 Nov decision said for OMP.

**So the design is OMP's with less in it.** `ab profile install claude` runs the same hardened container
(sealed networks, squid with `packages` egress and no model-host rule, nothing mounted but the tree) and
its script only clones each catalog at the declared sha into `<tree>/<marketplace>`, verifies HEAD,
checks with python that the clone's `.claude-plugin/marketplace.json` names itself as declared and lists
the plugin, and writes `state.json` from the clones. No agent command runs -- there is no install step,
and `claude plugin install` would write into a config dir no session has. The tree lives at
`~/.config/agentbox/claude/plugins/`, beside OMP's. A session mounts it read-only at
`/run/agentbox/claude/marketplaces` and merges `extraKnownMarketplaces` and `enabledPlugins` into the
copied `settings.json`, generated from the same `plugins.toml` (merged into, not over, anything the
profile's own settings.json declares). Generating rather than committing the keys keeps container
paths out of the profile repo and makes `--no-profile` drop them for nothing.

**Choices made on the way:**

- `plugins.sections_for(agent)`: Claude takes `[[plugin]]` only. An `[[npm]]` or `[[repo]]` entry in a
  Claude profile is refused by name ("cannot be used by this agent"), not installed as nothing.
- **Lockdown loads no Claude plugins**, as it loads no OMP extensions (15 Oct): a plugin can carry
  hooks and MCP servers, and lockdown is "nothing runs unasked". The profile's skills still load there.
- A declared plugin whose catalog the tree lacks is named in a warning and not enabled: an
  `enabledPlugins` entry for a directory that is not there would be a startup error inside the sandbox,
  reported to nobody. Staleness (plugins.toml edited since the install, tree built against another
  Claude Code version) is reported through the same `installer.staleness` OMP uses.
- `session._check_setup` now accepts an adapter mount under the agent's config dir (`state_mount`) as
  well as under `SessionSetup.mount_root` -- the pair `_add_profile_mounts` already allowed and its
  docstring already claimed. Claude's root is `/etc/claude-code`, and only with approvals on, so
  without this a Claude adapter could mount nothing. The adapter makes the mount point itself, under
  the state dir, for the reason `_own_mount_point` gives.
- The Claude profile's `tools/check.py` now applies the installer's rules (all four keys, unknown key
  and OMP-only section are errors, charset and length, shorthand-or-https source, 40-hex ref), so
  `check` cannot pass what `ab profile install` refuses -- which is the failure this started from.

**Not verified from inside a sandbox, and the gate for this item:** one `ab profile install claude` on
the host, then a real session in which `/egm-review` is in the skill list and the session log shows the
mount. The read-only result above used removed write bits, not a bind mount; `make claude-live` is
where that is proved, as `make omp-live` proved it for OMP on 6 Nov. `${CLAUDE_PLUGIN_ROOT}` resolving
to the mounted directory for an in-place plugin is inferred (it is the only copy), not observed.
`make test`: 1150 -> 1179.

## 2026-11-09 · One project is one directory under `projects/`; a project's state knows its root

**What.** The data dir (`~/.local/share/agentbox`) used to hold project state at the top level, beside
agentbox's own directories: `<name>/<agent>/` (state, inbox, `session.lock`), `backups/<name>/` and
`built-images/<name>.json`. It is now

    projects/<name>/project.json        the identity: name, root (real path), created, previous_roots
    projects/<name>/<agent>/            state and inbox, as before
    projects/<name>/backups/            grant snapshots, and agent-state-<stamp>/ from reset-state
    projects/<name>/built-images.json   the gate's record of the project's builds
    projects/<name>/session.lock

`logs/`, `tmp/<session>/`, `ephemeral/<session>/` (keyed by session) and `profiles/<agent>/` stay at the top.
`config.py` documents the layout; `layout.py` holds the migration and the identity. `backup.snapshot`/`retain`
take the project's backups directory, `builtrec.path_for` and `projectlock.path` derive from
`config.project_dir`, and the two scans that walked the data dir skipping a hand-kept list of own names
(`projectlock.projects_with_locks`, `profile.all_inboxes`) read `settings.projects_on_disk()`.

**Migration.** `cli.main` calls `layout.migrate` after loading settings: each of the three old places is
renamed under `projects/<name>/` (same filesystem, atomic; a live session's bind mounts follow the inode).
A name that is not a project name, or whose destination already exists, is left and named in a warning --
guessing is how two projects' state would get merged. `trial/` (tests/trial) joined the own-directory list
so it is not mistaken for a project.

**Identity and a reused name.** `ab project rm` keeps the state so that re-adding reattaches it (29 Oct above,
"The host-owned agent profile, and the inbox": rm prints what stays, add prints what it reattached). That was right for the same project and a quiet merge for a
new project under an old name: it inherited the old memory, inbox, backups and the built-image record, which
decides what the dev tier may run -- cross-project movement, the thing the threat model is about -- and
`purge` did not remove the record either, since it lived outside `<data>/<name>/`. Nothing on disk said which
root a state directory belonged to; the registry entry was the only link and `rm` deletes it. Now
`ab project add` writes `project.json`, and on a name that already has state:

- same root: reattaches, as before, and says so;
- no identity yet (state from before this change): reattaches and writes one -- `add` is the only thing
  that knows the root;
- a different root: refused, naming both roots and the three answers. `--fresh` archives every agent's state
  and the built-image record to `backups/agent-state-<stamp>/` (grant backups stay; they are of the old
  root, and retention ages them out), then writes a new identity. `--reattach` keeps everything and records
  the old root in `previous_roots`. `ab project purge <name> --yes` deletes the directory whole.

`ab init` runs the same check before it writes a tree. A session start compares the registry's root with
the identity (`layout.check_session`) and refuses a mismatch, which only a hand-edited `projects.toml` can
produce; a missing identity is written from the registry there.

**Why now.** Asked where sessions' files go, the listing of the data dir showed twelve project directories
mixed with six of agentbox's own, and reading `cmd_project_purge` against `builtrec.path_for` showed the
record it left behind.

**Not changed.** Session names (`ab-<agent>-<project>-<n>`) and the kept-log names. `ab project set` still
cannot move `root` (rm + add, which now runs the identity check). `make test`: 1179 -> 1203, with
`tests/unit/test_layout.py` covering the layout, the migration (including the collision and the
not-a-name cases, and that `ab` migrates before any command), the identity (same root, different root
refused with nothing saved, `--fresh`, `--reattach`, both flags, legacy state, `ab init`, the session-start
check both ways), purge, and `remove_everywhere`. Not verified here: a real migration of the host's data
dir -- the sandbox has none -- so the first `ab` on the host after this is the gate; it prints what it moved.

## 2026-11-10 · The `mask` setting: a project's own masks, on top of the secret names

**What.** A per-project list, `mask`, set with `--mask PATH` on `ab project add`/`set`/`ab init`
(`--clear-mask` empties it). Two forms:

- a **name** (`data`, `state.json`) masks every file or directory of that name anywhere in the project's
  grants, the way `.env` is masked -- the walk is the secret masks' own (`mask_skip` folders not searched,
  symlinks not followed);
- a **path** (`./data`, `deploy/state`) masks exactly that path under the root. The leading `./` is what says
  "root only", so it is kept, not normalised away.

A directory becomes an empty **read-only** tmpfs (`secrets/` is a writable one; the spec's §4 asks for
EROFS on create, and nothing should be writable into a cover that is dropped at teardown). A file gets the
empty mask file. A path that does not exist is created as an empty directory and masked, so a mask added
before the data appears is not a silent no-op (spec §4). The masks are added to the plan after the secret
masks and the swap: one mount per destination, the later wins, so a masked `.env` is masked and not
substituted. Nested masks collapse to the outer one through the existing N2 rule. A grant root itself is
never masked. Absolute paths, `..`, and the characters a mount option cannot carry are refused by the
validator at store time (`projectkeys._mask_paths`).

**What a mask means elsewhere, all through the existing mechanisms:** `mounts.hidden` includes it, so
`grantcheck` treats it as unreadable -- a compose data bind to it, a database under it and the foreign-uid
warning for it all go; `mounts.covered` includes it, so the gate refuses a spawned container's bind that
reaches it (spec §6.2, the bypass the measurement found) and a build context must carry it empty; the
pre-session backup excludes it with the other covers; and `_write_scan_state` adds every tmpfs cover to the
end-of-session scan's skip list, since a host service writing into a live data directory during the session
would otherwise be reported as the session's change. The history-secrets check is unchanged: it keys on the
secret names.

**Why now.** `ab project add` on a real project was refused for `data/` (a compose data bind, owned by a
container uid) with no answer short of acknowledging the exposure or moving the application's data layout.
`docs/agentbox-masked-paths.md` had measured exactly this case on 5 Oct and `TODO.md` said the named-volume
default would serve "until a real project forces it". The user asked for both ends -- extra mounts and extra
masks -- so a project of any layout can be made to fit; `--data-ro`/`--data-rw` were already the mount end.

**Why `mask` and not `masked_paths`.** The flag reads as the others do (`--mask data` beside `--mask-skip`,
`--swap`), and the key names the list of what is masked. The spec said its names were not prescriptive.

**Not built.** `ab init --data-bind` with the user-named `--data-backup` (the template half of the 6 Oct
contract); the dev-swap for directories (`dev/data` shown at `data`), which the user's question also
touched -- a directory bind over a cover is a different mechanism and nothing asked for it yet; the spec's
in-session errno probe as an itest. `make test`: 1203 -> 1234.

## 2026-11-10 · Two nouns: `ab project` and `ab session` hold every verb; `ab screen` is the workspace

**What.** The command tree is now

    ab project init <template> <name> [settings]     was: ab init <template> --name <name>
    ab project add | set | show | check | ls | rm | reset-state | purge | accept-*
    ab project selftest <agent> <name> [--json]       was: ab selftest --agent A --project P
    ab session start <agent> <project> [--shell] [--no-tty] [--no-profile] [--timeout] [-- ...]
                                                      was: ab run [--agent A --project P | A P]
    ab session attach <project | session id>          was: ab attach <project>
    ab session ls | preview | kill | gc
    ab screen start <builder> [reviewer] [--layout L] [--agent A]   was: contrib/ab-ws
    ab screen attach | ls | kill <project>; layouts; config
    ab profile | image | keys                         unchanged

Every session verb takes a project name or a session id through the same resolution (`attach` and
`preview` took one or the other). Every required agent argument is a positional with the two choices
(`session start`, `project selftest`, `keys rotate`, `image build`); the optional agent filter on the
`profile` verbs stays a flag, because there it narrows a listing rather than naming the subject.
`--agent`/`--project` flags are gone from `start`; the init name is a positional. No aliases: the launcher
is still pre-release, as the 7 Oct entry said when the `session` namespace was made.

**Why.** The 7 Oct entry kept `run` and `init` at the top level as "the hot-path verbs that create". Two
things changed that reading. `attach` arrived on 29 Oct at the top level and is not a creator verb, so the
rule was already broken; and once there is a `session` noun, "start one" is its most natural verb, with
`add`/`rm` for the record and `start`/`kill` for the process saying something true about each noun. `init`
is project creation and nothing else, so it sits beside `add` as the second way in. `selftest` spins up a
throwaway session to prove one project's boundaries, so it is a check of the project's configuration,
beside `check`. `add` was considered for sessions and rejected: a session is a foreground process, and
`ab session add claude web` would block the terminal until the agent exits.

**`ab screen`.** `contrib/ab-ws` became `agentbox/screen.py`, and a noun with `ab session`'s verbs: a
workspace is one tmux session per project, `ab-<project>`, so `start`, `attach`, `ls` and `kill` name a
project like the session verbs do, and `layouts` and `config` replace the script's `--list` and
`--print-config`. `start` looks both projects up in the registry and refuses an unregistered one with the
`ab project add` message before tmux is touched (the script opened the workspace and let the agent pane
fail); every pane opens in the project's registered root rather than the current directory, so the old
`reviewer_dir` config key is ignored; a project that already has a live session gets an `ab session attach`
pane instead of a `start` that would be refused; a workspace already open is refused with the attach and
kill pointers. `ls` joins the tmux list with the launcher's own liveness, so it shows each workspace's
project and its live session id. The same layouts are read from `<config dir>/screen.toml` (the old
`ab-ws.toml` when the new name is absent, so AB_CONFIG_DIR moves it with the rest). The agent comes from
`--agent` (default claude) or a pane's own `agent` key. The script had been typing `ab run <project>` with
no agent, which `run` has refused since the positional form landed, so it was already stale. tmux is
checked for at run time and named in the refusal; `--dry-run` prints the tmux commands and the tmux query
is one function, which is how the tests cover it without tmux. The design doc's `ab ws` (step 7) is this;
`screen` is the name chosen.

**Churn.** One regex sweep over the launcher, its docs and its tests (`ab run` -> `ab session start`,
`ab attach` -> `ab session attach`, `ab init X --name Y` -> `ab project init X Y`,
`ab selftest --agent A --project P` -> `ab project selftest A P`, `ab-ws`/`ab ws` -> `ab screen`), the
usage generator's command tree, the Makefile's probe target, the integration and live tests' argv, and
the two profile repos' instruction and README mentions of `ab run --no-profile`. Older entries above keep
their spellings; they mean the forms here. `docs/USAGE.md` regenerated.

## 2026-11-10 · `--help` lists everyday commands first and keeps the rest under `advanced`

**What.** Every `--help` now lists its commands in the order a user meets them, not the order the code
grew in, and splits them in two. The listed block holds the everyday ones; an `advanced ... (rarely
needed; --help on each)` section underneath holds the rest, which still parse exactly as before:

    ab               project, session, screen        | advanced: profile, image, keys
    ab project       init, add, ls, show, set, rm    | advanced: check, selftest, accept-grant-exposure,
                                                       accept-history-secrets, reset-state, purge
    ab session       start, attach, ls, kill         | advanced: preview, gc
    ab screen        start, attach, ls, kill         | advanced: layouts, config

argparse lists subcommands in insertion order, so the everyday order is the parser's construction order
(`cli.parser`). The advanced ones are taken out of argparse's listed block after they are added
(`demote`, which edits the subparsers action's own list of shown choices -- setting `help=SUPPRESS`
after the fact prints the sentinel literally) and written into the epilog (`finish`). `docs/gen_usage.py`
follows the same order, so `USAGE.md` reads the same way. `tests/unit/test_cli.HelpIsOrderedForPeople`
pins the order, the split, and that every advanced command still runs.

**Why.** Asked for by the user: alphabetical or accidental order makes a new user read `accept-grant-exposure`
before `add`, and the host-setup nouns (`profile`, `image`, `keys`) are done once per machine, not per day.

## 2026-11-10 · Toulmin integration (gate B) and clone mode, on branch toulmin-gate-b

**What.** `docs/agentbox_toulmin_integration.md` fixed the interface; this builds its section 1 against the
stub `tm` in `tests/toulmin/tm-stub.sh`. New module `agentbox/toulmin.py` (start, token, session mounts, MCP
entry, must-not-mount, mount list and hash, confirm, serve, end). Two project settings: `toulmin` (bool,
posture: cleared by a preset change, False tightest so lockdown refuses it) and `mount` (`checkout` |
`clone`, no looseness order). `session.clone_root` makes the clone and the branch; `mounts.remap` turns the
clone-walked plan into the agent's view at the owner's path; `_write_meta` carries the Toulmin record and
the clone so `kill` and `gc` can send `end` without the launcher; `_guarded` names the exit reason;
`teardown` takes `exit_reason` and sends `end` after the scan, before the lock. `AGENTBOX_AGENT` joins
`AGENTBOX_SESSION`. Adapters gain `mcp_server`/`mcp_remove`. `ab project clean` removes old clones. The
contract's deviations and the artifacts are in `docs/toulmin/artifacts-stub-2026-11-10.md`.

**Decisions on the way.**
- The grant scan runs over the OWNER's tree in clone mode too, so the acknowledgement recorded at `add`
  still matches; the clone can only hold less (nothing untracked or ignored).
- Clone mode with the dev podman tier is refused rather than half-built: the gate resolves bind sources
  on the host, where the owner's path is the checkout, and the grant volume, cover ids, foreign-uid check
  and unmasked-secret walk would all have to translate into the clone. Fail closed, named in TODO.md.
- The serve child's pid file is in the session run dir, not `services/<session>/`: that directory is
  removed early in teardown and `end` must run (after the scan) before `serve` is stopped.
- No pre-session snapshot in clone mode: the owner's checkout is not mounted and the clone is kept.
- The mount list is derived from the audited `podman run` argv itself (every `--mount`/`--tmpfs`), not from
  a second computation, so the hash is over what the container is created with.
- **Audit rules unchanged.** `hardening.py` is untouched. What changed is the allowlist fed to it: the clone
  directory joins the allowed bind sources (the root bind's source in clone mode), and the three session
  mounts (socket directory, bridge, token file) join it too; destinations needed nothing, `/run/agentbox`
  was already allowed. The socket-directory mount passes the existing socket rule because the rule looks at
  the source itself, which is a directory, not the socket in it -- which is the contract's own ask.
- The Claude MCP entry goes into the per-project `.claude.json` (user scope) and is removed at teardown;
  `claude --mcp-config` exists at the pinned 2.1.318 (probed in this sandbox) and would have done as the
  fallback.

**Not verified in this sandbox (no podman):** the agent's in-container view and the `podman inspect` grep;
`tests/integration/test_toulmin.py` produces them on the host. The OMP subprocess-environment probe is
`make omp-env-probe`. `make itest` has not run for this branch.

## 2026-11-11 · `mounts.hidden`: a dev-swap in a read-only grant hides its target too

**What.** `mounts.hidden` counted a dev-swap bind as hiding the real file behind it only when the bind was
writable (`not m.ro`, since 3f96aa8). A `data_ro` grant with `.env` and `.env.dev` binds the stand-in
read-only, so the grant scan reported the real `.env` as an unmasked secret although the agent sees the
stand-in. The clause meant to keep the read-only covers (`.git/hooks`, `.git/config`, compose files) out of
the hidden set, but every one of them binds a path onto itself, which the `src != dst` test already
excludes. The clause is gone. `test_mounts ... test_a_dev_swap_in_a_read_only_grant_hides_its_target`.

**Why.** Found while building reviewer projects (the `review-of` branch, not merged: Tim chose a separate
clone instead). It only ever produced warnings, because `data_ro` findings never refuse, which is likely why
it went unnoticed. **Audit rule change:** the grant scan treats a read-only swap as covering its target.

## 2026-11-11 · Reviewer projects are separate clones, synced on the host (`--reviews`, `ab project sync`)

**What.** A project key `reviews = "<builder>"` and `agentbox/review.py`. `ab project add <name> --reviews
<builder> --preset P` clones the builder's repository next to its root (`<parent of builder root>/<name>`)
unless a root is given (the root positional is optional only with `--reviews`), puts `/reviews/` in the
clone's `.git/info/exclude`, and registers it; if registration then fails, the clone it made is removed. An
existing directory is reused only if it is a clone whose `origin` is the builder's root. `ab project sync
<reviewer | builder> [--branch B]` (an everyday verb): refuse tracked changes in the clone; `git fetch
--prune origin`; `git checkout --detach origin/<builder's current branch>`; copy the reviewer's
`reviews/*.md` to the builder's `.review/` and note when `.review/` is not ignored there. Allowed while
either session is live. `review.check` at add/set/sync: builder registered, not itself a reviewer, this
project nobody's builder, root's origin is the builder's root. `ab project rm` refuses a builder with
reviewers and prints the clone's path for a removed reviewer (rm never deletes files). Session notes tell a
reviewer what it is, that it cannot fetch, and where reviews go. `reviews` is not security-relevant: it
grants nothing in a session.

**Why.** Tim (11 Nov) decided against the read-only shared-root design (`review_of`, branch `review-of`,
not merged) in favour of "a review project having a separate repo which periodically syncs across", with
reviews handed to the builder as files, and asked for the sync to be part of `ab` rather than a script.
A separate clone needs no grant-rule exception: the two projects overlap nothing. A shared hand-over
directory was not an option: the builder reading what the reviewer writes is the overlap F3 refuses, so the
host copies instead. Placing clones in agentbox's data dir was not an option either (a protected path no
grant may enter), and /tmp loses reviews at reboot, so the clone sits next to the builder. Fetch plus a
detached checkout rather than `pull`: the reviewer never commits code, so nothing can conflict.

**Host-side safety (new surface: the host now runs git in, and copies between, two agent-written trees).**
git: `core.hooksPath=/dev/null`, `core.fsmonitor=false`, no submodule recursion, `origin` re-confirmed
before each fetch. Copy: directory fds opened `O_NOFOLLOW|O_DIRECTORY`, files opened `O_NOFOLLOW` relative to
them, `S_ISREG` and a 1 MB cap checked on the open fd, destination opened `O_NOFOLLOW` too; nothing deleted.
Each is mutation-checked in tests/unit/test_review.py (the one surviving mutant, dropping `--detach`, is
equivalent: checking out a remote-tracking ref detaches anyway).

## 2026-11-11 · `ab project sync` names a clone-mode builder's session clones; the OMP probes require `AB_PROBE_PROJECT`

**What.** When the builder of a reviewer runs in clone mode (`session.mount_mode_of`, the rule behind
`Session.mount_mode`, now a function so `review.sync` can apply it to a registry entry), the sync prints a
note after the checkout line: the builder's sessions commit on `agentbox/<session>` in
`projects/<builder>/clones/<session>/`, not in the root the clone fetches from; the clones present there; and
the owner's fetch that brings a session branch into the root, after which `ab project sync <reviewer>
--branch agentbox/<session>` reviews it. The sync itself does not fetch from the clones: that would create
branches in the owner's repository from the launcher, which the clone-mode design forbids (10 Nov). The
Makefile's `AB_PROBE_PROJECT` lost its default `agentbox`: the probe targets stop with a message asking for a
registered project with no running session.

**Why.** Without the note, a reviewer of a Toulmin project saw the owner's last fetched state and nothing of
the session's work, with no sign that anything was missing (found when `toulmin-build` got a reviewer). The
probe default was a project name that exists on no host but the one it was written on, and even there it was
the live one; the run of 11 Nov failed on it twice before the right name was found.

## 2026-11-11 · The OMP env probe leaked the session's keys; it now redacts every value that could be one

**What.** `tests/manual/omp_env_probe.sh` had `run \`env\` through omp` inside a double-quoted `echo`: bash
ran `env` and printed the session shell's whole environment, `AB_KEY_*` values included, to the terminal
and `/tmp/omp-env-probe.log`. Tim's run of 11 Nov did exactly that; the five keys were rotated. The script
now passes every line it prints through `redact`: values are kept only for `AGENTBOX_*`, `OMP_*`, `PI_*`,
the proxy variables and a few shell basics; secret-looking names get `<redacted, N chars>`, everything else
`<N chars>`; the model is asked for names only and its answer is redacted too. `tests/unit/test_omp_env_probe.py`
runs the script with a fake `omp` and a planted key, for both blocks.

**What the run showed, and did not.** The session shell's environment holds every mounted key as
`AB_KEY_<PROVIDER>` [certain: that is the leaked block]. OMP's own process inherits that shell's environment,
so a tool subprocess it starts most likely inherits the keys too [likely, not shown: the model block ended in
`timeout`'s SIGTERM after 120 s without an answer, so contract 3.5 is still unverified]. This is the known
shape of env-delivered keys: the agent owns the key for the session, and the egress proxy's allowlist (model
APIs plus package registries and GitHub) is what bounds where it could go. The fix for that is the deferred
model-key gateway (CLAUDE.md), not a probe. A probe is also worth running only when `config.yml` names a
default model the session can reach; without one, `omp -p` has nothing to answer with.

**Why the probe prints names.** A probe's job is to say which variables exist, never what they hold; the log
is meant to be pasted into a conversation and a decisions entry, which is where the values went.

## 2026-11-12 · Probe result: what OMP's subprocesses inherit (Toulmin contract, deliverable 5)

**What.** `make omp-env-probe` answered on 12 Nov (OMP 18.13.3, local model `llama-cpp/Qwen3.8-27B-UD-Q4_K_XL`,
`--no-profile`). The variable names in a shell command the agent runs, as the model pasted them (values were
never printed), split by origin:

- *Launcher, passed through unchanged:* `AGENTBOX_SESSION`, `AGENTBOX_AGENT`, `AB_KEY_<PROVIDER>` for every
  mounted key (five in this run), `HTTP(S)_PROXY`/`NO_PROXY` in both cases, `PUPPETEER_PROXY`,
  `PUPPETEER_EXECUTABLE_PATH`, `GIT_AUTHOR_*`/`GIT_COMMITTER_*`, `PIP_*`, `HOME`, `PATH`, `PWD`, `TERM`,
  `container`, `NODE_VERSION`, `NO_UPDATE_NOTIFIER`.
- *Added by OMP:* `PI_SESSION_ID`, `PI_SESSION_FILE`, `OMPCODE`, `AGENT`, `CLAUDECODE`, `CI`,
  `__PI_NATIVE_VARIANT_CACHE`, and a block of non-interactive settings (`PAGER`/`*_PAGER`, `EDITOR`,
  `VISUAL`, `GIT_EDITOR`, `GIT_TERMINAL_PROMPT`, `SSH_ASKPASS`, `GPG_TTY`, `DEBIAN_FRONTEND`,
  `NO_COLOR`, `LESS`, `PYTHONUNBUFFERED`, `TF_INPUT`, `TF_IN_AUTOMATION`, `npm_config_*`, `PNPM_*`,
  `YARN_*`, `CARGO_TERM_PROGRESS_WHEN`, `COMPOSER_NO_INTERACTION`, `CLOUDSDK_CORE_DISABLE_PROMPTS`,
  `AWS_PAGER`, `GH_PROMPT_DISABLED`).
- *Removed by OMP:* nothing from the launcher's set was missing.

**So, for Toulmin:** a tool-run `tm` sees `AGENTBOX_SESSION` and `AGENTBOX_AGENT` (contract 1.4) and can key
on them; OMP does not scrub or rename them. It also sees every `AB_KEY_*`: the keys are in the environment of
every command the agent runs, which settles the 11 Nov entry's [likely] as [certain]. `CLAUDECODE` being set by
OMP is OMP's own compatibility shim and not a sign of Claude Code; Toulmin should key on `AGENTBOX_AGENT`,
not on that.

**The same day's `make omp-live`** (`AB_LIVE_MODEL=llama-cpp/...`): step 2 passed end to end -- the model
answered through squid (`POST 192.0.2.2:8080 200` in the proxy log), drove the browser to pypi.org and ran
debugpy; no key in any log, state file or output. Step 1 never started: `ab: podman images --format timed
out` (the launcher's 120 s podman timeout, on a host that was still under memory pressure), so the run is
recorded as FAIL and is to be repeated for a clean pass. Not run, by Tim's decision: a cloud model through
OMP (`AB_LIVE_MODEL=anthropic/...`), so whether OMP's provider SDK clients honour `HTTPS_PROXY` for chat
calls -- the 11 Nov run's `getaddrinfo ENOTFOUND` for api.anthropic.com beside proxied discovery CONNECTs --
stays open. OMP's startup discovery does reach api.anthropic.com, api.openai.com and openrouter.ai through
the proxy in every run.

**Update, same day.** Repeated with memory free: `make omp-live` PASS at ee48c0d -- OMP answered `AB_OK`
through the proxy in 58 s (1 model request, 1780 bytes), browser and debugpy worked, no key in any log, state
file or output (5 keys checked), sessions torn down. omp-live writes no pass record of its own (claude-live
does); this entry is the record.

## 2026-11-12 · OMP's `config.yml` is an overlay (`PI_CONFIG_FILES`), not a mount over `agent/config.yml`

**What.** The host's `~/.config/agentbox/omp/config.yml` is now mounted read-only at
`~/.omp/agentbox-config.yml` and named in `PI_CONFIG_FILES`; `~/.omp/agent/config.yml` is no longer a mount
point but an ordinary file in the per-project agent state, which OMP may write. OMP ranks `PI_CONFIG_FILES`
overlays above its global `config.yml` and below explicit `--config` overlays (reference/omp/settings.md,
"Precedence"), so: host file beats what a session saves; the lockdown `--config` beats the host file. No
seed, no overlay and no variable. `tests/unit/test_omp.py` pins the mount, the variable and the absence of a
mount at `agent/config.yml`; `tests/integration/test_step3_omp.py` additionally does OMP's own save gesture
(write a temp file, `mv` it over `agent/config.yml`) inside a session and requires it to succeed. The itest
has NOT run for this change (no podman in the builder's sandbox); it is the gate, and Tim runs it.

**Why.** Tim's first interactive OMP session with a `config.yml` seed (12 Nov) died at startup, right after
OMP confirmed its settings, with `EBUSY: resource busy or locked, rename '…/agent/config.yml.<id>.tmp' ->
'…/agent/config.yml'`. OMP saves settings atomically by write-and-rename; a rename onto a bind mount is
EBUSY. The 11-12 Nov probes and omp-live never hit it because `omp -p` saves nothing. The 4 Nov property --
agentbox's copy is the only authority, the host OMP's own config is never read -- is kept and strengthened:
before, a session could not change its effective config at all; now it can write `agent/config.yml`, but
the host overlay still wins for every key it sets. Rejected: copying the file into the state dir writable
(the Claude `settings.json` precedent): the agent could then loosen settings the host set, and OMP reloads
config on change. Not touched: `mcp.json` and `mags-codedev.yaml` are still mounted at OMP's own paths; if
OMP ever saves either by rename the same failure appears there and the same fix applies.

**Consequence for users.** A session's `/model` or `/settings` change persists in that project's
`agent/config.yml` across its sessions, except for keys the host file sets, which it cannot override.

## 2026-11-13 · The boot-time storage sweep no longer fails the command it rides on

**What was seen.** Three session starts failed with `ab: podman images --format timed out`: `make omp-live`
step 1 on 12 Nov, and `test_bun_reaches_the_local_model_through_squid` in two step 3 runs the same day. All
three were the FIRST session of a run, and the nine later tests of the same step 3 run passed. The 12 Nov
record above called the first one memory pressure; that was wrong. Measured on the host with memory free:
`podman images --format json --filter label=agentbox.user-layer=omp` took 3 min 28 s, then 2.3 s, then
1 min 39 s, on a store of 1465 images (63 GB, 85 % reclaimable). The cause is `gc_once_per_boot`: the
itest harness gives every run a fresh run dir, so the boot marker is absent and the first `ab session start`
runs `session.gc`, whose `gc_images` and `gc_user_layers` each list images as JSON; the 120 s podman timeout
raised out of the sweep and failed the session start with it. On the host the same thing waits for the
first `ab` after a reboot.

**What changed.** `gc_once_per_boot` catches the sweep's `AgentboxError`, warns with the error and the by-hand
command (`ab session gc`), and still writes the boot marker: the sweep is maintenance and the session is not,
and a marker left unwritten would make every following command pay the same wait until one got through.
The dead-session part of `gc` runs before the image listing, so what was torn down before the timeout stays
torn down. Unit test in `test_sockguard.GcOncePerBoot` (mutant without the guard: error).

**Not changed, open.** Why the listing is slow and erratic on this host is not settled. Guessing: podman
computes image sizes for the JSON format and the size walk is what goes cold; `--format '{{.ID}}'` answered
in 3.9 s warm, but a cold measurement of the template form is still to be taken. If it holds, the two sweeps
and `any_built` can list ids with a template and inspect only the matches. `podman system df` also shows
53.6 GB reclaimable: `podman image prune` on the host would shrink the store the listing walks, which is
Tim's call, not the launcher's.

**13 Nov, after the fix.** Tim ran `podman image prune`; the same JSON listing then took 27 s. The failing
test passed on its own (`PI_PROXY_UNSET`, `STATUS 503` from squid: the local model server was not answering
at that moment, which the test accepts; the proxy path is what it checks). With the earlier run's nine
passes, step 3 is green at this commit and the `config.yml` overlay entry above is verified. The sweep
warning did not need to fire; the guard stands for the next cold or large store.

## 2026-11-13 · OpenRouter through OMP goes through squid; the MAGS plugin entry was dead; two omp-live fixes

**Cloud provider through the proxy: settled for the OpenAI-compatible path.** `AB_LIVE_MODEL=openrouter/
z-ai/glm-5.3-flash make omp-live`: OMP answered `AB_OK` in 45 s and drove the browser and debugpy in step 2.
A session has no route out but squid, and the access log shows the turns as TLS tunnels: 5 KB CONNECTs to
openrouter.ai at startup (discovery) and a 54 690-byte one in step 2 (the tool-use turn). So OMP's
OpenAI-compatible client honours `HTTPS_PROXY` for chat calls. The 11 Nov `getaddrinfo ENOTFOUND` for
api.anthropic.com is therefore specific to the Anthropic SDK path and stays open; Tim does not test the
Anthropic provider through a third-party route (ban risk, his decision, 12 Nov). No key in any log, state
file or output (5 keys checked).

**The report said "0 model request(s)" beside that PASS.** `model_calls` counted plain-HTTP requests only,
which is how the LAN model is reached; squid cannot see inside a tunnel. `tls_tunnels` now counts
successful CONNECTs apart, the INFO line prints both, and "nothing reached a model" needs both to be zero.
Denied CONNECTs (403) count as neither. Unit tests on the real log lines.

**`cp -al` across filesystems.** omp-live brings the real plugin tree beside its temporary config dir with
hard links; `/tmp` and `~/.config` are different filesystems on this host, so every run printed "could not
link the plugin tree" and ran without plugins. `bring_plugin_tree` falls back to a plain copy and says
which it did. Unit tests with a fake `cp`.

**`ab profile install omp` failed on MAGS, and the entry was wrong, not the installer.** `omp plugin link
.../mags-codedev/mags-codedev-extension`: "package.json not found". The profile's `[[repo]]` pinned
MAGS-CodeDev at d44fea8c (4 Nov); MAGS-CodeDev commit 3d3d8a4c (3 Nov, "chore: drop the OMP extension,
keep its manifest-design guide") had removed that directory, and at the pinned ref there is no
`package.json` anywhere in the repository. MAGS is a standalone Python CLI whose README says it runs as its
own agentbox agent, not as an OMP plugin; the profile already vendors its manifest-design skill. The entry
is removed from agentbox-profile-omp's `plugins.toml` (its status test now names pi-session-stats). The
other two `[[repo]]` entries have a `package.json` at their refs (checked on GitHub). To be rerun by Tim:
`ab profile install omp`, then a session should list egm, the four npm plugins and the two repos, and the
tree should have `.agentbox/install.json` and `marketplaces.json`.

**Open, from the same failure.** The install script is fail-fast (`set -eu`) and copies `marketplaces.json`
last, so one broken `[[repo]]` also lost the marketplace file the already-installed egm needs, and the tree
was left half-built with no lockfile (sessions warned, correctly). Either order the fragile `link` steps
after the state and marketplace copies, or fail before touching the tree by checking each repo's
`extension_dir` has a `package.json` at the ref. Not built today.

**`podman images` after the prune.** Tim ran `podman image prune`; the JSON listing that took 3.5 min
cold and 27 s after the prune took 1.0 s warm, the same as the template form. The cold comparison between
the two forms was not taken, so the size hypothesis in the entry above stays a guess; the sweep guard
stands either way.

## 2026-11-13 · After the MAGS entry went: the plugin tree builds, loads in sessions, and omp-live passes with OpenRouter

**`ab profile install omp`.** The first attempt died at `podman run --rm timed out`: the install container
ran under the launcher's default 120 s podman timeout, which is sized for `podman inspect`, not for three
clones and six npm installs behind the proxy on a cold host. The second attempt finished inside it. The
install run now gets `installer.RUN_TIMEOUT` (1800 s); unit test pins that the container call carries it.
The tree reports 1 marketplace (egm@egm) and 6 npm (the four declared packages plus pi-session-stats and
pi-content-audit, which `omp plugin link` registers the same way), and holds `install.json`,
`marketplaces.json`, `state.json`. A session (`profile omp bd6a2ce6c6d97081`, commit 90ec8b4) lists all
seven and has `~/.omp/marketplaces.json`; none of the "no plugins installed" / "no readable install.json"
warnings appear.

**`make omp-live`, `AB_LIVE_MODEL=openrouter/z-ai/glm-5.3-flash`, at 98a9287.** PASS: `AB_OK` in 40 s;
12 TLS tunnels, 55 244 bytes; browser and debugpy worked; every session has a proxy log; no key in any log,
state file or output (5 keys); sessions torn down. The plugin tree was brought by the new copy fallback, so
this is the first omp-live run that ran with the installed plugins present. Not asserted by the run: that a
plugin actually loaded (nothing in the one-turn prompt exercises one); the session listing above is the
evidence that OMP sees them.

The `probe` project is purged.

## 2026-11-15 · `make itest` at 24a1ddb: 189 of 190, the one failure a test still pinning the old config.yml mount

Tim's full run: 190 tests in 62 min, one failure, `test_omp_isolation.test_omp_home_is_isolated`, asserting
`agent/config.yml` is read-only. That was the design until 12 Nov; the overlay entry above made it
per-project writable state, and I updated the step 3 test but not this one. The test now asserts the new
design: the overlay `~/.omp/agentbox-config.yml` refuses writes, `PI_CONFIG_FILES` names it, a write to
`agent/config.yml` succeeds and lands in the project's state dir, and the host seed is unchanged by it.
Unverified here (no podman in the sandbox): the module is to be rerun by Tim. Everything else in the run
passed, including the step 5 and 6 modules, token-at-rest and Toulmin.

The run ended with the Makefile's warning that token-handling files (`agentbox/adapters/omp.py`,
`agentbox/session.py`) changed since the last passing `make claude-live` (40eba970, 10 Nov): the overlay
and the sweep guard touched them. `make claude-live` is Tim's to run; a pass is to be recorded here.

**Later the same day.** The rewritten isolation test did not run on Tim's host: its probe script is an
f-string and `{dark: titanium}` was read as a Python expression, so the module raised NameError at import
and unittest printed no tally. Braces escaped; a new unit test (`test_itest_modules_import`) imports every
integration module under `make test`, skipping by name only a module that needs a host binary this machine
lacks (step 1, `systemctl`), so a broken itest module fails the fast suite instead of reaching the host.
Mutant (the unescaped brace) fails it. `make test`: 1300, OK. `make claude-live` passed at c62f59e (AB_OK
through the proxy, egress locked; WebSearch works, WebFetch refused, Bash works; token in no log, state
file or output) -- the pass record is Tim's to commit.

**Result, 15 Nov.** `test_omp_isolation` on Tim's host at d674607: `Ran 1 test in 36 s, OK`; the probe
read `OVERLAY_RC=1` (the overlay refuses writes), `CONFIG_RC=0` (agent/config.yml is writable, and the test
found the save in the project's state dir and not in the seed), `PLUGINS_RC=1`, `MARKETPLACES_RC=1`,
`PI_CONFIG_FILES=/home/vmuser/.omp/agentbox-config.yml`. With the 189 passes of the 24a1ddb run on code
unchanged since, `make itest` is green at d674607 by combination; `make claude-live` passed at c62f59e. The
config.yml overlay is now verified by both integration modules that touch it.

## 2026-11-15 · A failed plugin install keeps the previous tree; `mags-codedev.yaml` is no longer a seed; MAGS stays external

**Installer (Tim: yes).** The install is built in `<tree>.building`, which is what the container mounts at
`~/.omp/plugins`; the lockfile is written there, and only then is it swapped into place (`rename` the old
tree aside, `rename` the new one in, remove the old). A failure of any kind -- the container, no state, the
lockfile -- removes the staging directory and leaves the previous tree and its lockfile untouched, and the
error says so ("The previous tree at ... is kept as it was."). A first install that fails leaves nothing. A
session that has the old tree mounted keeps it: a bind mount follows the inode. Each `omp plugin link` is
now preceded by `test -f <ext>/package.json`, failing with a message that names the `[[repo]]` entry, the
URL, the ref and the fix, because OMP's own message named none of those (13 Nov). Unit tests: the mount is
the staging dir; a failed second install keeps the first's tree and lockfile; a failed first install leaves
no tree; the guard line precedes the link and names entry and ref. Mutants: install into the tree directly
(two tests fail); no guard (one test fails).

**`mags-codedev.yaml` (Tim: yes).** Removed from the OMP adapter's user files, the unit test, design.md's
mount table and the profile repo (`build.sh` SEEDS, README, checker docstring). Reason: MAGS-CodeDev
f48ef34 (4 Nov) dropped the `~/.omp/agent/mags-codedev.yaml` path; its message says a config left there "is
simply ignored". The mount could only ever have been a no-op since then. `mcp.json` stays as the one
optional seed.

**MAGS as an agentbox agent (Tim: no).** Tim keeps MAGS-CodeDev outside agentbox: it does not align exactly
with agentbox's goals, and a separate container is more modular. Nothing of MAGS remains in the launcher
but the `bin/mags-codedev` entry in the `~/.omp` whitelist (omp.py docstring, design.md row), which is the
omp-env-era wrapper and is mounted only if the host has it; left as is, to be dropped with that whitelist.

**16 Nov, on Tim's host.** `ab profile install omp` at e54f833 built in the staging directory and swapped
in: "1 marketplace, 6 npm", lockfile written, and `~/.config/agentbox/omp/` holds `config.yml models.yml
plugins profile` -- no `plugins.building`, no `plugins.previous`. The installer change is verified on real
podman for the success path; the failure path has the unit tests.

**16 Nov, the session that proved it.** A `probe` session at bb7c301 listed 7 plugins (`omp plugin list`:
egm, the four npm packages, the two linked repos) and no MAGS line. Its one warning read "no mcp.json ...
OMP starts without them ... `cp ~/.omp/agent/config.yml`": the text was written for a list of three seeds.
`_missing_seeds_note` now words it for what is missing (singular or plural, the config.yml advice only when
config.yml is, a one-clause MCP hint when only mcp.json is). Unit test on the three shapes.

## 2026-11-16 · Review 2026-11-16: fixes and the decisions they carried

An independent review of the whole tree (gate, session, installer, CLI, paths, scan, the guard hook, tests,
adapters, the two profile repos, config, build, hygiene, docs) produced a numbered findings table; the fixes
were made the same day in an agentbox session (no podman, so unit tests only), one commit per item, each
behavioural fix with a unit test that failed before it. Host gates (`make itest`, `make claude-live`,
`make omp-live`, `ab profile install claude|omp`, both selftests) are Tim's to rerun on this tree and record
here. The rule for every fix was: grep design.md and decisions.md first, and do not regress a recorded
intention. The decisions the fixes carried, by package:

- **Masks and grantcheck (items 28, 15; session package, `b843324`).** `mounts.MASK_FILES` is the ONE list
  of secret names (grantcheck's `SECRET_FILES` is the same object; the history check and the swap-target rule
  already read it): `.env`, `.env.*`, `*.env`, `.netrc`, `.pgpass`, `*.pem`, `*.key`, `*.p12`, `*.pfx`,
  `*.jks`. `grantcheck.DATA_SUFFIXES` adds `.sql` and `.dump` (same 1 MB floor, so a schema-only `.sql`
  passes). `MASK_EXEMPT` is unchanged and stays exact names, so `example.env` is masked while `.env.example`
  is not; the session notes list the full set and the exemptions. **Why:** the 6 Oct known-limitations entry
  accepted that a secret under another name gets past the masks; the review listed six conventional names
  and two data shapes (`pg_dump` output) that cost nothing to add. **Consequence:** a project whose git
  history holds one of the new names is refused at the next `ab session start` until
  `ab project accept-history-secrets` -- the existing rule on a longer list. `mounts.git_overlays` now parses
  each covered `config`/`config.worktree` for `core.hooksPath`, `include.path` and `includeIf.<cond>.path`:
  a target inside a read-write grant is covered read-only (dir or file); one outside every grant, or
  unreadable, is a grantcheck finding (`git config points outside the grant: ...`), so the session refuses
  rather than running with a hooks path the cover does not reach. The launcher's own git calls on
  agent-written trees (`_history_masked`, `clone_root`) run with `scan.GIT_SAFE` and
  `GIT_CONFIG_NOSYSTEM=1`/`GIT_CONFIG_GLOBAL=/dev/null`, as the scan and the review sync already did.
  design.md's threat-model bullets, Project secrets, grantcheck and git-cover bullets updated (`b36a666`).
- **The dev swap's mount point (item 37; session package).** Creating an empty 0600 `.env` as the mount
  point where a read-write grant has `.env.dev` and no `.env` is the documented behaviour (29 Sep, "Dev
  swap") and is kept. Changed: in a `data_ro` grant nothing is created on the host (the swap for that
  directory is skipped with a note: a read-only grant is not ours to write into), and a target that exists
  as something other than a regular file (`.env/` as a directory, a FIFO) is skipped and noted instead of
  failing `podman run`.
- **Docs (items 30-32 and the reviewer's low items; `d56de4a`, `1555ef8`, `14ba37a`, `a729667`).**
  `CLAUDE.md` is rewritten for an agent working on agentbox from the host or from inside a session (the
  builder-on-the-host text and the spike narrative are gone; the two spike facts the tests still rest on
  moved into design.md's Spike results). `docs/progress.md`'s Status table is the ONE built/deferred/not-built
  list: `TODO.md` §1.1 (MAGS as three session features, reversed on 15 Nov) is deleted, its deferred table
  no longer carries built rows, and design.md's "Planned / not built" is a pointer plus the two design-level
  items. design.md, PERSONALIZATION.md and INSTALL.md describe the plugin tree, the base images and the
  per-project backups as the code has them (`~/.omp` whitelist, images "derived from omp-env/claudecode",
  `backups/<project>/<timestamp>`, `mags-codedev.yaml` as a seed: all gone); the stale `ab run|attach|kill|ls`
  names in the Toulmin contract and the canary probe are the `ab session` verbs.
- **Gate (items 1, 2, 8-13, 42-44).** Containerfiles are read as buildkit reads them: instructions split on
  its whitespace class, heredocs only as whole `<<name` words found with a port of its word splitter, an
  unterminated heredoc refused. Create bodies with non-ASCII field names are refused (Go folds `ſ` to `s`,
  Python's `lower()` does not), and an image mount's image is checked after create. A request head with a bare
  CR, LF or NUL, a non-token name or two `Transfer-Encoding` headers is refused; bytes after a plain request are
  dropped; the build holder's PID is re-checked after the context is spooled; `removeImage` is refused.
  **Closes the deferred A4 low "image reads not scoped" (1 Oct):** reading an image the dev tier cannot run
  answers 404, and `GET /libpod/pods/json` is answered by the gate, filtered to the session's checked pods, since
  an image's config carries its ENV and sockguard cannot scope pods. Clients get a 60 s idle timeout while a
  request is read and at most 128 connections; a crashed post-create check removes the object and refuses.
  **Deviation:** exec records of an unverified container are kept, not pruned (`test_g7` expects them to work
  once the container is verified); the record is capped instead.
- **Session (items 16-18, 35, 36, 38, 39, 41).** A flock guard serialises stale-lock clearing, and
  `force_release` removes only the holder it judged gone. Teardown warns, with the manual command, when a
  removal fails. The Toulmin record is written before `clone_root` can fail, and without its token.
  `prepare()`'s teardown runs with signals blocked. Every container runs with `--http-proxy=false` (podman's
  default copied the host's proxy variables in). The token directory is a protected path. The session log
  names the plugin tree it mounted (`installer.read_lock`).
- **Installer and adapters (items 3, 21, 22, 40).** The staging tree is untrusted output: after the run any
  symlink in it whose target is absolute or above the tree refuses the install (npm's relative
  `node_modules/.bin` links are kept), and the lockfile is read and written without following links. One
  install per agent at a time (flock on `<tree>.lock`, which stays); staging is removed on any exception; a
  symlinked `.previous` is refused and a leftover one with no tree is put back. Lockdown's managed policy
  carries the profile's `permissions.deny` and `hooks`, read from the host profile, never the state copy;
  `allow` rules are not carried (review 2026-10-01 #2). An OMP `baseUrl` with userinfo, a query or a fragment
  is refused. A `[[repo]]` named like a `[[plugin]]` marketplace is refused; the `node_modules` reservation
  is dropped.
- **CLI, config, paths (items 4, 5, 14, 29, 46-50).** **Deviation from the review's wording (item 5):**
  protected home paths are compared as written and at their realpath, and `/tmp` and `/var/tmp` are refused
  as grants themselves (`paths.SHARED_SCRATCH`), not added to `SYSTEM`, which would refuse every private
  directory below them, the unit fixtures' included. `--podman TIER` now sets only the tier and keeps `live`
  (§Presets treats them as separate capabilities). Purge and clean validate the name; promote refuses an
  inbox item holding a symlink; malformed TOML is an `ab: <path>:` refusal; registry and token writes fsync
  and refuse a reused temp file; an empty `projects.toml` is refused, not read as "no projects".
- **Scan and selftest (items 6, 26, 27, 45).** A secret-scan match is shown as its first four characters,
  length and a short hash (was: the first 12 characters, so a short secret printed whole). A NUL byte no longer
  silences the scan and a failed grep is reported as "secret scan failed"; files that are not regular are
  recorded as `special:<kind>` and never opened (a FIFO hung teardown). With podman access on, a missing
  canary is a FAIL, per §Selftest "every guarantee is checked"; probe arguments are base64-encoded because a
  path with a space was split.
- **Build and tests (items 7, 19, 20, 33, 34, 52, 53, 55).** `make test` no longer runs the guard; `make check`
  runs both, so one failure no longer hides the other. Host-only make targets and `install.py` exit 2 when
  `AGENTBOX_SESSION` is set; recipes run under bash with pipefail (`itest` keeps plain `-c` so its freshness
  tail runs). The Python 3.11 floor is declared in `pyproject.toml` and checked at start. The spike kit is
  deleted (design.md's Spike results records what each spike established; nothing called it), `KICKOFF.md`
  moved to `docs/reviews/2026-09-29-kickoff.md`, and `tests/fixtures/omp/tree.txt` removed (`tests/ompfake.py`
  builds the tree; the 30 Sep entry above cites it, git history keeps it). No LICENSE was added: the owner
  has to choose one.
- **Duplication consolidated (item 56).** One path-containment helper (`fsutil.inside`), one private-file
  writer (`fsutil.write_private`: fresh temp, `O_EXCL|O_NOFOLLOW`, exact mode, fsync, rename), one
  `mask_skip` resolver (`mounts.mask_skip_paths`), one git-author lookup (`session.git_user`), one podman
  label-filter builder (`podman.label_filters`). Two copies were weaker and their behaviour changed:
  `ab project init` reads the git author as sessions do (settings, else `git config --global`, 10 s timeout,
  a value with a newline ignored), so an identity set only in the system config or in the repository it was
  run from is no longer used (TODO §2.2); and the generated session files that were truncated in place
  (squid.conf, the sockguard yaml, gate.json, Claude's managed settings, OMP's generated files, the Toulmin
  token and confirm/end JSON) are now written atomically, never through a link. Each is written before the
  container that reads it starts.
- **Modules split along their seams (item 54), no behaviour change.** `gate.py` keeps the `Gate` class and the
  handler; its schema tables, Containerfile reader, mountinfo parsers and HTTP framing moved to `gate_schema`,
  `gate_dockerfile`, `gate_mounts` and `gate_http`. `session.py` keeps the `Session` class; `project`,
  `historysecrets`, `notes`, `infra`, `state`, `liveness`, `lifecycle` and `sessionlock` took the rest (the
  lock went to its own module, not into `liveness`, because taking it reaps through `teardown` and `gc` needs
  `liveness`: one module would be a cycle). `cli.py` keeps `main()` and the parser scaffolding; each noun has
  its module (`cli_project`, `cli_session`, `cli_profile`, `cli_keys`), and `warn` lives in `cli_common` so
  they need not import `cli` back. Every moved name is re-exported from its old module. `gate.py` stays over
  1000 lines because the `Gate` class alone is about 1600 and was not cut across files.

## 2026-11-16 · Host gates on the fixed tree: itest, check, claude-live and omp-live pass

Tim's runs at d074d80. `make check` and `make itest` pass, and so does `make claude-live`. `make omp-live`
failed first: run without `AB_LIVE_MODEL` and with no `config.yml` seed, OMP fell back to its own default
provider, Anthropic, and gave up after 10 retries on `getaddrinfo ENOTFOUND` for api.anthropic.com, the
11 Nov failure of OMP's Anthropic client that is still open (squid tunnelled every model host with 200; the
403s were OMP probing providers outside the allowlist). Not a regression: both recorded passes set the model.
Rerun with `AB_LIVE_MODEL=openrouter/z-ai/glm-5.3-flash`: PASS, `AB_OK` in 53 s, 12 TLS tunnels; browser and
debugpy worked; every session has a proxy log; no key in any log, state file or output (5 keys); sessions
torn down. Both runs warned "plugins.toml has changed since the last install": the omp profile commits are
not deployed yet, so `ab profile install omp` is still Tim's. The missing-seed note's "Create they there
yourself" now reads "Create them".

## 2026-11-16 · Profiling `ab`: podman waits, not Python; sidecars log to files and stop at once

**How it was measured.** `ab.log` now times every podman call (ms start line, end line with elapsed ms and
exit code). `tests/perf/` builds five projects (40 files or 20 000 files + 100 MiB of git-ignored blobs +
100 commits; script and build presets; clone mode) and runs each `ab` command under cProfile, with the
session running `bash -c` instead of an agent. Tim's run, 5 rounds at 542a15c
(`perf-results/20261116-135454`): a script-preset session took 19 s (small) / 29 s (big), a dev-tier one
66 s / 81 s. `ab`'s own Python was under 1 s on the small tree; cProfile charged the 20 000-file walks about
7 s, but it inflates call-heavy Python roughly tenfold (the mask matcher measured 0.1 s unprofiled against
1.2-1.7 s profiled), so the real figure is nearer 1-2 s.

**What the time was.** (1) `podman logs` on this host's journald driver: 6.6-11 s for the one call that
waits for squid, 3.4-8.7 s for each sidecar log kept at a dev-tier teardown, on logs of 5-50 KB. (2)
`podman rm -t 5` sat out its whole timeout on the proxy and the holder (`/bin/sleep` as PID 1 ignores
SIGTERM): 6 s per session, 14-15 s in the dev tier. Together about 14 of 19 s and 42 of 66 s.

**Changes.** Every sidecar (proxy, sockguard, sockguard-dev, holder) runs with `--log-driver=k8s-file`, so
`podman logs` reads a file in podman's container directory; it is removed with the container, after
teardown has kept the logs. Teardown removes those four with `-t 0`; their logs are already kept and none
holds state. Every other container of the session keeps `-t 5`: the agent's own, and what the agent ran in
the dev tier, which may be a database. The secret-name matcher is one compiled regex, and the gate's N6
check calls it instead of its own copy of the loop (TODO 4.2's second matcher).

**A bug the run found.** Clone mode could not start a second session without `ab project clean`: the clone is
kept after the session, the next session took the same number, and `clone_root` refused "already exists".
Session numbering now skips a number whose clone directory exists.

**Not measured, kit bugs since fixed.** The 140 MiB build context through the gate (both dev projects
tagged `localhost/abperf:1`; the gate rightly refused the second project's build of the first's name) and
clone mode's steady state (the bug above). cProfile also swallows `ab`'s exit status, so every run read
`rc=0`; run.sh now classifies a run from its output and analyze.py leaves failed runs out of the medians.

**Also seen.** In-session `podman images` 7.4 s, with the gate passing the request in milliseconds: the
host's podman listing (13 Nov). Sockguard's `podman run -d` varied 0.8-6.6 s with no pattern; watch.

**Rerun at 49f2bb5, 3 rounds (`perf-results/20261116-143542`).** Medians, before → after: small session
19.5 → 6.8 s; small dev-tier 66.4 → 20.7 s (about 6 s of it the in-session test steps); big tree 28.8 →
13.4 s; `ab project check` on the big tree 2.3 → 1.5 s; selftest 65.1 → 24.3 s. Clone mode now starts
every round (13.4 s). All under cProfile, which inflates the file walks, so unprofiled starts are faster
still. **Open: a large build context fails in the dev tier.** The big tree's build (about 150-250 MB of
context: 100 MiB of blobs, 20 000 files, `.git`) failed every round with exit 125 after 6-8 s. The gate
allowed and spooled it, then got `BrokenPipeError` forwarding it, and sockguard-dev logged no request.
Sockguard's README says oversized bodies on its bounded tar inspectors get `413 Payload Too Large`, without
naming the limit [likely the cause; the limit is unverified]. The agent sees only a failed build.

**Follow-up, same day: a cut-off build says why.** When the upstream stops reading a build context (EPIPE or
reset while the gate forwards the spooled tar), the gate now reads what the upstream answered before it
closed and relays it: the upstream's status (413 from sockguard's bounded tar inspector), its message, how
much of the context got through, and the advice to keep large files out with a `.containerignore`. With no
answer it is a 502 that says the connection closed. Before, the agent got a 403 "request refused
(BrokenPipeError...)". The refusal stays a refusal; only its status and words changed. `tests/perf` has a
`build-limit` scenario (run by name) that builds 16-384 MiB contexts in one dev-tier session to find the
size the dev tier refuses; the session notes will name it once it is measured.

**Measured, and the size theory was wrong.** `build-limit` (`perf-results/20261116-151514`): contexts of 16,
32, 48, 64, 96, 128, 192, 256 and 384 MiB of one random file all built (1-13 s). The big tree's 122 MiB
context failed again, now with the new message: "cut off after 0 MiB ... closed the connection without a
reply", 11 s after the gate allowed it. Size was not the limit; time was. The gate connected to sockguard
before spooling and checking the context, and sent nothing until that was done: about 1 s for one large
file, 8-11 s for 20 000 files. sockguard closed the idle connection before the request head arrived
[likely a header-read timeout; its value is not confirmed]. A build's upstream connection is now opened
after the spool, just before the head is sent. No context-size note goes into the session notes: none was
found up to 384 MiB.

**Seen, not acted on.** Several `build-limit` builds were cache hits on images other sessions had built
(identical `FROM busybox` + `RUN true`), and the gate logged them `not-recorded` ("not this build's"), so
they are not this project's builds by the gate's record. Whether the agent can then run the tag it just
built depends on `dev_images`; worth checking when a real project hits it.

**Verified on the host.** After da7ad8e the big tree's dev-tier build passes: `perf-results/20261116-165034`,
three rounds ok, 33.6-35.7 s per command, in-session build of the 20 000-file context 10.7-12.0 s. One
earlier round (`20261116-164058`) took 105.8 s with the page cache cold after `build-limit`: the history
scan 26 s (0.3 s warm), grant backup 12 s (2 s), git-dir walk 7.6 s (0.2 s), the build 30.6 s; Python's
own time stayed small, so it was disk reads, not code. A large repo's first session after its files leave
the cache costs about a minute more before the agent starts. Noted, not acted on.

## 2026-11-16 · Long session steps say what they are doing, the backup with a percentage

**What.** A `toulmin-build` session sat for 18+ minutes with no output: its pre-session backup was rsyncing a
65 GB, 147k-file tree (much of it `.local-tools/` toolchains and three distro rootfs). Every start and end
step that can be long now prints a line once it passes 2 s, a heartbeat every 15 s, and its duration
(`progress.py`). The backup's heartbeat carries a percentage: the share of rsync's file list done
(`--info=progress2 --no-inc-recursive`, reading `to-chk=N/total`), not rsync's byte percentage, which leaves
out hard-linked files and so ends a mostly-unchanged `--link-dest` backup at about 33%. A single very large
file holds the percentage still while it copies. The walks (grant check, masks, scan state, history) get
elapsed time only: a percentage needs the total, which is a second walk.

**Why this way.** Lines, not a redrawn terminal line: the steps print their own warnings, and runs are captured
by `ab run` and the perf kit. Overhead measured on 20 000 files: none above noise (3.3-4.0 s either way).

**Also fixed.** Ctrl-C during the backup left `<snapshot>.incomplete` behind (only an rsync error removed it);
any interruption now removes it.

**Not done.** `.local-tools`-style trees remain expensive to back up. `mask_skip` cannot be used for one that
holds `.pem` CA bundles (grantcheck refuses them as unmasked); moving such toolchains out of the root, as a
`data_ro` grant, is the advice.

## 2026-11-17 · The backup leaves out folders tagged as caches (CACHEDIR.TAG)

**What.** The pre-session backup no longer copies a folder holding a `CACHEDIR.TAG` that starts with the
spec's signature line (bford.info/cachedir). Cargo writes one into every `target/`. design.md's backup bullet
lists it with the other build caches.

**Why.** The 16 Nov entry blamed `.local-tools/` for `toulmin-build`'s slow start. Measured on 17 Nov:
`.local-tools/` is 9.7 GB, `target/` 56 GB (52 GB in `target/debug`), and the last snapshot 53 GB. The bulk
was Cargo's build output, which Cargo rebuilds and which the tag exists to mark as safe to leave out.
`target` is not added to EXCLUDE_NAMES because in other projects (Maven aside) a `target/` can be source;
the tag is the tool's own statement. A tag without the signature line does not count.

**Cost.** One extra walk per grant, before rsync. It skips what the backup skips (EXCLUDE_NAMES, `mask_skip`,
the covers) and does not enter a tagged folder. It finds the tag in each folder's listing rather than
opening a file per folder. Measured in a session on 20 000 files in 7 600 folders: 0.9 s, against 1.6 s for a
bare `os.walk` of the same tree. That is about a quarter on top of rsync's 3.3-4 s for a tree with no cache,
and it removes 56 GB from toulmin's copy.

**Restore.** A restored snapshot has no `target/`; the next `cargo build` recreates it.

**Also fixed (17 Nov).** Snapshot pruning, the cleanup of a cut-short backup, `ab project purge`,
`ab project clean` and a failed clone-mode `ab project add` removed trees with `shutil.rmtree`, which cannot
unlink anything inside a read-only folder. rsync -a keeps a folder's mode, so toulmin's 0555 toolchain
`bin/` folders made snapshots that pruning silently never removed (and 54 GB of `.incomplete` leftovers the
user's own `rm -rf` refused). `fsutil.rmtree` makes such a folder writable by its owner and retries; it
chmods only folders inside the tree being removed and follows no symlink.

## 2026-11-17 · `--podman none` clears the live-stack component too

**What.** `ab project set <p> --podman none` (and `add`/`init` with it) now stores `{tier = "none"}` with no
`live`, so on `build`, `pods` and `operate` the agent loses its read access to the live stack as well.
`--podman observe` and `--podman dev` keep the preset's or the stored `live`, as item 46 made them.

**Why.** The 16 Nov regression review found that "none" kept `live = observe`, so the word said "no podman
access" while the agent could still list, inspect and stat the live stack, and no flag removed it short of
changing preset. Tim chose to make "none" mean none (option A of three; the others were a notice, or no
change). "Keep watching the live stack, no dev stack" is `--podman observe`, or the `operate` preset.

## 2026-11-17 · `make omp-live` refuses without a model, and copies `config.yml`

**What.** TODO 2.2. omp-live exits 2 at once, naming `AB_LIVE_MODEL` and `config.yml`, when it has neither.
It also copies `~/.config/agentbox/omp/config.yml` into the run's temporary config with `models.yml`.

**Why both.** The TODO offered either. The refusal alone would have accepted a `config.yml` that the run then
ignored: omp-live runs with its own config directory and copied only `models.yml`, so the launcher never saw
the user's `config.yml` and OMP still fell back to its default provider. `config.yml` holds no keys and the
session mounts it read-only, as it does in a real session.

## 2026-11-17 · The end-of-session scan fingerprints executables by metadata and skips tagged caches

**What.** The scan's start and end records fingerprint an executable that is not a "file that runs later" by
inode, size, mode, mtime and ctime (ns) instead of a sha256 of its content, and do not enter a folder tagged
with a valid `CACHEDIR.TAG` (Cargo's `target/`). Files that run later (Makefile, `.envrc`, `.pth`, …) are
still compared by content. A start record written by earlier code (content hashes) is compared like with
like: those executables are hashed again at the end. design.md's step 5 line says so.

**Why.** Measured in a session on a 98k-file tree shaped like toulmin (sources, a tagged 80k-file `target/`
with 600 MB of executables, a toolchain folder with 200 MB): the record took 16.4 s, 2.1 s now. toulmin has
far more executable bytes (`target/debug` is 52 GB, plus `.local-tools`), and the record runs at the start
and again at the end of every session. Inside a cache, a rebuild changes every binary, so its entries were
noise in the report. Tim chose metadata plus skipping caches over the alternatives: caches only (toolchains
still hashed every time), metadata only (Cargo noise stays), or no change.

**Soundness.** The agent can set mtime back (`touch -r`) but not ctime: the kernel moves it on every write,
chmod, link and utime, and only a host clock change resets it, which a rootless container cannot make. A
replaced file has a new inode. Tested: a same-length rewrite with mtime restored is reported.

**Cost.** A file rewritten with identical bytes, or only chmod'ed and chmod'ed back, now reports as changed.
An executable the agent drops into `target/` is not reported; Cargo overwrites that folder on the next build.

**Also, same day.** The mask plan tested each file's type (two stats) before its name; the name comes first
now: 19.9 s to 0.9 s on the same tree (0c441a2).

## 2026-11-17 · `ab deploy`: the shape decided

**What.** Tim's decisions on `docs/deploy-proposal.md`, all as recommended:
- **D1, enforcement.** podman-compose runs in a short-lived runner container whose only podman access is the
  gate in a deploy mode, so every create, build and published port is checked as podman-compose makes it.
  This is design.md's "sockguard deploy profile, never the raw socket", made concrete; it is not a YAML check.
- **D2, source.** A commit, never the working tree: a clean tracked tree is required, the commit is copied out
  with `git archive` plus the real `.env`, and everything is built and run from that copy.
- **D3, egress.** The live stack gets its own podman networks with ordinary egress; never host networking.
- **D4, binds.** Binds outside the copy come only from a per-project `deploy_binds` allowlist.
- **D5, cgroup.** The live stack runs in the host's default cgroup, not agentbox.slice.

**Why.** The compose file, Containerfile and code are agent-written, and deploy is when they start running on
the LAN with real secrets. A static check misses build steps and podman-compose extras. Deploying the working
tree would let the agent change files between the review and the run. design.md is updated as each part lands;
the proposal file is deleted when the whole is built.

**Step 2 decisions (17 Nov, Tim, all as recommended).** The deploy-mode gate was built strict wherever §6 was
silent; four of those were Tim's call:
- **OOM score.** A deployed live service keeps the host default (0); session containers keep 1000, so they die
  first.
- **Timezone.** `/etc/localtime`, `/etc/timezone` and `/usr/share/zoneinfo` may be bound read-only without a
  `deploy_binds` entry; a writable bind of them is refused.
- **Stacks deployed by hand.** Their containers lack the deploy labels. The first `ab deploy` refuses and prints
  the `podman-compose -p <name> down` for the user to run (volumes kept). agentbox never removes what it did
  not create.
- **`external:` volumes and networks.** Refused unless the project lists the name in `deploy_external`.

Still strict and not asked about: static IPs and MACs, network IPAM options, and pods with an infra container.

**Step 3 (17 Nov, built strict where the proposal is silent; pending Tim's call).** The run is built
(`docs/deploy-proposal.md`, "Step 3 (built)"). Chosen strict, to be confirmed: a deploy trusts only its own build
record (`deploy-built-images.json`), never the sessions'; unlabelled `<compose_project>_*` volumes are refused
before the run (no adoption); `deploy_binds` may not overlap the project's own root or another project's grants;
`external:` objects are enforced in the gate (cfg `external_ok`), not by reading the compose file.

**Step 3 decision (17 Nov, Tim).** A hand-run stack's `<compose_project>_*` volumes cannot carry deploy labels
(podman cannot relabel an existing volume), so they are **adopted by name**. After the user has stopped the old
stack, `ab deploy <p> --adopt-volumes` lists them and asks on a terminal, then stores the names in
`deploy_adopted`. The deploy gate uses those volumes exactly as it uses `deploy_external` ones: by exact name,
existing, never created or removed. The alternatives were copying into new labelled volumes (twice the disk)
or refusing and migrating by hand.

**Also fixed in step 3 (17 Nov).** The deploy copy kept owner-only modes (0600/0700), so a container whose app
runs as a non-root user could not read files it was built from. The copy now keeps git's modes (0644/0755)
under a 0700 top directory. `.env` stays 0600.

## 18 Nov 2026: `ab deploy` verified on podman; the proposal folded into design.md

**What.** `make itest` ran `tests/integration/test_deploy.py` against real podman for the first time (Tim, 17-18
Nov). One failure, not in the deploy itself: `ab project show` printed `deploy_adopted (none)` for a stored
value, because show's resolved map left the key out (fixed in 8efea8a; a key missing from that map now falls
back to the Project field). The rerun passed 10/10, and `make itest` 200/200. `docs/deploy-proposal.md` is
deleted; design.md "Preview and deploy" now describes `ab deploy` as built.

**Why.** The proposal was a working document for the build; with every step built and verified, design.md is
the one spec again. The step 3 choices made strict above (the separate build record, `deploy_binds` not
overlapping any project's grants, `external:` enforced in the gate) stand as built and are written into
design.md; Tim has not separately confirmed them, and they can be loosened later if a real stack needs it.

## 18 Nov 2026: `ab deploy` takes a compose file outside the root (`deploy_compose`)

**What.** A new project setting, `deploy_compose` (`ab project set <p> --deploy-compose deploy/compose.yaml`):
the compose file's root-relative path. Unset, the deploy looks at the root as before; set, the commit must
hold that file and the runner passes it to `podman-compose -f`. The `.env` check and copy stay at the root.
A path through a symlinked directory is refused (the copy keeps tracked symlinks).

**Why.** Tim's stacks all keep the compose file in `deploy/` with the real `.env` at the root (his answer, 18
Nov), so "a compose file at the root" (the proposal's point 9) excluded every real project. A setting rather
than a search: which file runs live should be stated, not guessed. podman-compose resolves the file's relative
paths from its own folder, still inside the copy, so the gate's bind rule is unchanged. Not changed: `${VAR}`
substitution reads `.env` from the compose file's folder (podman-compose's rule), not the root's, exactly as
when the stack is run by hand from `deploy/`; `env_file: ../.env` is unaffected.

## 18 Nov 2026: deploys restart `always`, and may publish on loopback

**What.** The deploy-mode gate forces `restart: always` (was `unless-stopped`) and requires it after the
create. A port in `deploy_ports` may be published on 127.0.0.1 as well as on `lan_addr`; any other address is
still refused. The `pod` template's live compose file uses `always` too.

**Why.** Restart: podman's own `podman-restart.service` (rootless) runs `podman start --all --filter
restart-policy=always`, checked on Tim's host, so an `unless-stopped` stack stays down after a reboot. The
proposal's `unless-stopped` was my error; `ab deploy` would have left every stack it started down after a
reboot. Loopback: a stack fronted by a local reverse proxy or tunnel publishes on 127.0.0.1; that is less
exposed than the LAN address, which is already allowed (Tim agreed, 18 Nov).

## 18 Nov 2026: `ab deploy` has a contract; it does not adapt to every layout

**What.** design.md "What `ab deploy` deploys" lists seven rules a deployable project meets (a clean commit; one
compose file at the root or `deploy_compose`; secrets in the root `.env`; live state in the stack's named
volumes or absolute `deploy_binds` outside every project root; ports on the LAN address or loopback; no
privileged/caps/devices/host namespaces; restart, cgroup and limits set by agentbox). Stacks that need more stay
hand-run.

**Why.** Trying a real hand-run stack (18 Nov) showed the cost of adapting: its live database was inside the
repo, so the copy would start on an empty one, and making that work means binding into the agent-writable root
or running files the review never covered. Tim asked whether a tool that only works in defined situations is
acceptable and agreed it is, if those are defined ahead of time and agents are told them while they build.
Rule 4 is the existing grant rule (code in the grant, live data outside it) applied to deploys. Rejected: an
exception for masked directories inside the root (keeps such a layout, but bends the copy-of-a-commit
guarantee).

## 18 Nov 2026: the deploy contract is checked before a deploy, and agents can check it themselves

**What.** `deploycheck.py` checks a compose file against the contract with the project's values, one line per
rule with the fix. `ab deploy` runs it on the compose file at the commit and refuses on a FAIL before anything
starts; dev-tier sessions get a copy at `/run/agentbox/bin/deploy-check` with the values in
`/run/agentbox/deploy-contract.json`, and their instructions say to run it after changing the live compose file.

**Why.** Tim, 18 Nov: an agent building a container project should be told how to build it to fit, and the
rules should be known ahead of time, not found halfway through a deploy. The gate stays the enforcement; the
check moves the feedback earlier. YAML needs a parser the stdlib lacks, so the host parses in the base image
(no network, no mounts, stdin only) rather than adding a dependency; the agent images have PyYAML through
podman-compose. Deviation: `--check` used to start nothing at all; it now runs that one parse container. A
first `--check` (no LAN address or ports stored yet) warns on those rather than failing.

**Also (18 Nov):** the `pod` template's live volume is declared `data`, not `<n>_data`: podman-compose prefixes
the project name, so the old spelling became `<n>_<n>_data` while every doc said `<n>_data`. Its AGENTS.md points
at `deploy-check`, and a test runs the check on a fresh pod project. The check no longer warns about a
`restart: always` the deploy would set anyway.

## 18 Nov 2026: the repo carries no detail of the user's host, network or projects

**What.** `config.py` has no committed default for `model_host`, `host_addrs` or `lan_targets` (empty); the
user sets them in `~/.config/agentbox/agentbox.toml` (docs/INSTALL.md step 0), and `make itest` copies them
into each run's config. Unset, OMP gets no local-model provider and the selftest reports the model case as a
SKIP and the missing LAN cases as a FAIL, both naming the setting. The guard hook's live-stack names come from
an untracked `~/.config/agentbox/guard-live-stacks`. Tests use documentation addresses (RFC 5737) and made-up
names; the docs, reviews and the claude-live pass log were generalised (no hostname, addresses, project or
service names, ports or host measurements). Git history is left as it is (Tim, 18 Nov).

**Why.** Tim, 18 Nov: minimise cross-contamination between his repos and this one, so nothing slips through;
the repo is pushed to GitHub. Values that only make sense on one host belong in that host's config, not in the
defaults. Unset defaults fail loudly where they matter (selftest, itest) instead of quietly probing someone
else's network.

## 18 Nov 2026: `ab deploy <p> --down`, with `--volumes` off by default

**What.** `--down` stops and removes a project's live stack (containers and networks with both deploy labels);
`--volumes` also deletes the stack's own labelled volumes, and always asks on a terminal. Adopted, external
and unlabelled volumes are never removed; images and deploy copies stay.

**Why.** A real deploy of a scaffolded project (18 Nov) showed there was no way to remove a deployed stack but
podman by hand, i.e. working around the tool that started it. Tim: keep the volumes by default, with a flag to
delete them that is off by default. Data deletion is never a script's decision, so `--yes` does not apply to
`--volumes`.

## 18 Nov 2026: the `pod` template's app stops on SIGTERM

**What.** The scaffolded `app/main.py` installs a SIGTERM/SIGINT handler that exits 0 (closing the server). A
unit test starts a fresh scaffold's app, sends SIGTERM and requires exit 0 within 3 s. The `python` template is
not a server and is unchanged.

**Why.** The app runs as the container's PID 1, which gets no default signal action, so `podman stop`, `rm -f`
and every redeploy of a fresh scaffold waited the full 10 s and then SIGKILLed it.

## 18 Nov 2026: a read-only project root (`code = ro`, the `planner` preset)

**What.** A preset setting `code` (`ro` | `rw`): `ro` binds the project root read-only, handled like a
`data_ro` grant (masks and the swap still apply; no git or compose covers in it; not backed up or scanned at the
end; grantcheck refuses only what reading can leak). New preset `planner` (research's values, `code = ro`,
`packages` egress). Every built-in states `code`; a user preset inherits lockdown's `rw`. A `data_rw` grant inside
a read-only root and the dev tier with one are refused at load; clone mode falls back to checkout with a note.
The gate's `ro_roots` include the root (inert while the dev tier is refused). `ab project show` and the agent's
instructions say the root is read-only and where writes go.

**Why.** `research` read as read-only and was not; a planner session should be unable to edit the code by
mistake. Tim took the proposal's recommendations (`docs/readonly-root-proposal.md`): D1 plans in a `data_rw`
grant outside the root (no in-root hole), D2 refuse the dev tier, D3 `packages` egress, D4 user presets stay
`rw`, D5 checkout instead of clone, D6 no `.env` created for the swap, D7 Toulmin role stays `writer`, D8
`research` unchanged (description corrected). Proposal steps 3-4 are therefore not built; step 2 (git hooks
paths in read-only grants) is built separately.

## 18 Nov 2026: git configs in read-only grants are read for paths in writable grants

**What.** `mounts.plan` now finds the git dirs of `data_ro` grants and passes them to `git_overlays`, which
reads their configs (`core.hooksPath`, `include.path`, `includeIf.*.path`) and covers read-only any target in a
read-write grant, exactly as for a read-write repo. No cover is added inside the read-only grant itself. In
`grantcheck.scan`, an escape from such a repo whose target lies in a read-write grant (a symlink, a grant root)
is a finding, not a read-only-grant warning. A config or `.git` file in a read-only grant that cannot be read
still does not refuse the plan (a note, and a grantcheck warning, as before). (Changed for an unreadable config
19 Nov 2026: it now refuses; see that entry. An unreadable `.git` file still only gets a note.)

**Why.** Read-only root proposal, section 3 / step 2. Before, a `data_ro` repo whose config pointed its hooks
into the root or a `data_rw` grant got no cover there, and the owner's host git in that repo would run what the
session wrote. Rare today; the main case once a read-only root has a writable hole. Grantcheck does not report
a target the plan now covers (the proposal's wording, "a target inside some grant is not reported", reads as
asking for that; reporting a covered target would refuse sessions for something already handled).

## 18 Nov 2026: the Pi adapter (core), and `$` refused in the shared model seed

**What.** A third adapter, `pi` (`@earendil-works/pi-coding-agent@1.5.2`), treated like OMP and Claude: per-project
`~/.pi/agent`, the profile's skills and prompts, the inbox, keys through `ab keys`, Toulmin through Pi's built-in
MCP. Decisions P1-P6 in docs/pi-proposal.md. P5 tightens OMP too: `$` anywhere in `~/.config/agentbox/omp/models.yml`
is refused.

**Why.** Tim asked for Pi as "basically the same as OMP". Research showed the shape is shared but most details
differ (file names and formats, no approvals, project trust, built-in MCP, `${VAR}` key references), and that the
package first researched (`@mariozechner/pi-coding-agent@0.73.1`) is deprecated; everything was re-checked at 1.5.2.
P1: Pi has no tool approvals and `--approve` means "trust the repository", so approvals-on presets refuse Pi. P5:
since Pi 0.77 a `$NAME` in a models-file value expands an environment variable, so a seed header could carry
another provider's key to another host.

**Disagreement recorded (P6).** I recommended a fresh Pi agent dir per session, keeping only the conversation
history, because a session can leave files Pi loads at the next start (SYSTEM.md replaces the system prompt,
AGENTS.override.md replaces agentbox's notes, trust.json trusts a repo) and each Pi release can add another such
name. Tim chose per-project state like OMP; the known files are moved to the inbox at every start
(`pi.LOADED_AT_START`). The risk: a Pi upgrade that adds a loaded file name opens a way for one session to steer the
next until that list is updated, so checking Pi's changelog for new agent-dir files is part of every PI_VERSION bump.

**Fix (19 Nov):** `profile.migrate_legacy_seed` moved `~/.config/agentbox/pi/settings.json` into `pi/profile/` like a
pre-profile Claude seed, so Pi's settings seed vanished at the first session (found while building Pi packages). The
migration is now for the agents that had a pre-profile seed only (`profile.LEGACY_SEED_AGENTS`: claude, omp).

## 18 Nov 2026: Pi packages (`ab profile install pi`, step 2)

**What.** The Pi profile's `plugins.toml` takes OMP's `[[npm]]` and `[[repo]]` shapes (`plugins.AGENT_SECTIONS["pi"]`),
validated the same way; `[[plugin]]` is refused for Pi (no marketplaces). `ab profile install pi` runs in the same
hardened install container as OMP and Claude, against `agentbox-pi`, into `~/.config/agentbox/pi/plugins` (staging,
swap, lockfile naming the image). A session mounts the tree read-only at `~/.pi/packages` and adds a `packages` list of
local paths to the settings.json it generates. For a `[[repo]]`, `extension_dir` names the Pi package directory.

**Why these choices.** npm and git are driven directly instead of `pi install`: Pi's command writes the package into
settings.json, would need PI_OFFLINE off, allows npm install scripts, and installs into `<agent-dir>/npm` and `git`,
which sessions cover empty. Every npm call has `--ignore-scripts` (no package code runs at install) and
`--legacy-peer-deps`, which is what Pi 1.5.2 itself passes: Pi supplies its `@earendil-works/pi-*` packages to
extensions, and an installed copy of them breaks its module mapping. That flag is an addition to the command in the
step's brief. The installed npm version is checked against the declared one when the state is written. A `[[repo]]`
without a package.json is accepted (Pi loads a directory of conventional resource folders), unlike OMP's, which needs
one to link. Packages are listed only when declared AND present in the tree, as Claude's plugins are.

## 19 Nov 2026: first Pi host runs; pi-live step 2 now needs a token only the tool can return

`make pi-image` (1.5.2) and `test_pi_isolation` 2/2 OK on the host. `make pi-live` on the local model timed out:
Pi's CONNECT tunnels to the model server each closed after 300 s with no answer, and a plain `curl` to the same
server from the host hung too, so the server was busy, not Pi. With `AB_LIVE_MODEL=openrouter/z-ai/glm-5.3-flash`
step 1 passed (AB_OK in 11 s, one TLS tunnel), and step 2 failed correctly but for a test reason: the model
answered `AB_BASH_OK` straight from the prompt without calling bash, and the old check counted the prompt's own
echo in the events as "output". Step 2 now asks Pi to `cat` a file holding a random token and passes only when a
bash `tool_execution_end` (field names checked in Pi 1.5.2's dist) carries it.
Rerun at 2283257 with the same model: PASS on every line. AB_OK in 13 s; Pi called bash (`cat ab-bash-token.txt`)
and its result carried the token; three TLS tunnels, all to openrouter.ai; nothing reached npm, pi.dev or GitHub; no
key in any log, state file or output; sessions torn down. Still unconfirmed live: Toulmin through Pi's MCP, a real
`ab profile install pi`, and the local model server (busy at the time).

## 19 Nov 2026: the gate retries a podman 5xx on a lookup before failing closed

`make itest` at d1c2075: 207/208. `test_step6_covers` RODATA ran `podman run --rm` on the read-only grant and exited 0,
but the client printed `Removing container …: agentbox gate: podman could not look up container … (status 500)`,
which pushed the file's contents out of the 200 characters the test keeps. With `--rm`, podman removes the container
in the service while the client sends its own DELETE; the gate's ownership lookup for that DELETE reached podman
mid-removal. `Gate.inspect` now retries a 5xx twice (0.2 s, then 0.4 s): a lookup that settles to 404 is "no such
container" (which podman ignores for an already-removed container), one that settles to the object is used, and one
that stays 5xx is still an UpstreamError (502), as review L5 asked. `claude-live` PASS at d1c2075 the same day.

## 19 Nov 2026: Pi gets the local model server's models from the launcher

`build_models` adds the local model server (`model_host`) with a baseUrl and no `models`, which OMP fills by its
own discovery; Pi 1.5.2 needs a `models` list for any provider it does not have built in, so `pi_models` left the
server out and a user whose OMP seed does not list the local models had no local model in Pi. Pi's own discovery
does not fit (read in the 1.5.2 package, not run): its built-in `llama.cpp` provider discovers only a llama.cpp
*router* (`GET /models` with per-model status; a plain llama-server, Ollama or vLLM is refused), refreshes only for a
credential stored by `/login` (auth.json is `{}` and read-only here), and not at all under `PI_OFFLINE=1`
(`allowNetwork` is false), and an extension provider with `refreshModels` would be code we load into every session.

So the launcher, on the host, asks the server at session start (`adapters/pi.local_models`, `fetch_models`):
only a provider whose baseUrl is the configured `model_host:model_port`, `GET <baseUrl>/models`, directly (no
proxy; the server is on the LAN), no redirects followed, a 3 s timeout, at most 1 MiB and 200 ids, with that
provider's key file in the Authorization header when there is one (never in a message). The ids become
`models: [{id}]` in Pi's models.json. When the query fails or lists nothing, the provider is left out as before,
and the note now gives the reason and the exact seed entry to add to `~/.config/agentbox/omp/models.yml`. A seed
that lists the local models is used as it is and the server is not asked. OMP is unchanged: it still discovers
the models itself. Cost: a session start waits up to 3 s when the server does not answer. Pi's session notes
(AGENTS.md) now name the providers Pi actually got, not the ones before translation. Unit tests fake the query
(SettingsCase replaces `pi.fetch_models`), so none reaches a network. Not yet confirmed against the real server:
`make pi-live` on the local model.

## 19 Nov 2026: an unreadable git config in a read-only grant refuses the session

**What.** `mounts.git_overlays` no longer skips a git dir in a read-only grant whose config cannot be read: the
`AgentboxError` from `git_config_targets` refuses the plan, as it already did for a read-write grant, and names the
file with the fix ("make it readable or move the repo out of the grant"). `git_config_paths` now opens the file
itself first: `git config --file` exits 1 on a file it cannot open, the same code as "no such key", so a mode-000
config (or include) read as a clean one in EVERY grant, read-write included, and neither the plan nor grantcheck
said anything. `grantcheck.scan` makes the matching finding blocking for a read-only repo when there is a
read-write grant (it is reached only by a direct scan, since the plan refuses first). With no read-write grant at
all (`code = "ro"`, no `data_rw`), read-only configs are not read: there is nothing writable they could name.

**Why.** Tim's decision: the launcher cannot check an unreadable config for a hooks path or include pointing into a
writable grant, so the 18 Nov "grantcheck reports it" (in practice a non-blocking read-only-grant warning) left that
exact hole open. The silent rc 1 was found while writing the test. An unreadable `.git` FILE in a read-only grant
still only adds a plan note (unchanged; not asked for).

## 19 Nov 2026: `caps` has one value, "refused"; a stored "opt-in" is migrated, not refused

**What.** The `caps` setting accepts only `"refused"`. The built-in presets `build`, `pods` and `build-open` said
`"opt-in"`; they now say `"refused"`. `ab project show` no longer marks `caps` as ignored ("caps opt-in is not
built"): `refused` is what happens. Any other value is refused with a message naming `"refused"` as the only one.

**Migrate, not refuse.** A stored `caps = "opt-in"` (a hand-written registry entry, or a user preset file copied
from the old built-ins) is read as `"refused"`, with a one-line note on stderr once per place per command. A hard
refusal would have stopped that project from loading, and a preset file saying it would have stopped
`load_presets`, i.e. every command. `caps` has no CLI flag, so there is no "newly set via the CLI" path to refuse;
the next `ab project add`/`set` on that project saves the normalised `"refused"`. To make the read value the one
the ceiling compares, `presets._validate` now writes each validator's normalised value back (before it discarded
it; every other preset-key validator returns its input or an equal copy).

**Why.** Tim's decision: the gate refuses `cap_add`, devices and security options under every preset, so
`"opt-in"` claimed a posture agentbox does not have. Stop pretending.


## 19 Nov 2026: OMP and Pi sessions get the profile's AGENTS.md

Found while building `agentbox-profile-pi`: `adapters/omp.py` and `adapters/pi.py` generated `AGENTS.md` from the
sandbox notes alone, so the profile's own `AGENTS.md` (the shared working rules) reached no OMP or Pi session, though
the OMP profile's README said it was "folded into the session instructions". Claude's adapter has always appended
the profile's CLAUDE.md after the notes. Both now do the same (`omp.profile_instructions`): the notes first, then
the profile's `AGENTS.md`, read from `settings.profile_src(agent)` as Claude's is; nothing when the profile is off;
a symlink is not followed. `tests/unit/test_profile_instructions.py`.

## 19 Nov 2026: the masked-paths spec's in-session errno probe is an itest (written, unverified)

`tests/integration/test_mask_errno.py` ports `docs/agentbox-masked-paths.md` §5.1 to the itest harness and adds
§5.3's host sentinel. It runs in the session (a `claude --shell` session, so the agent image must be present), not
in a container the session starts, as §3.2 requires. A project masks `./data` (non-empty on the host), `./later`
(absent before the session), the bare name `state.json` and `cfg/.env` (also a swap target), beside the standard
secret masks. Expected: masked directories exist and list empty, EROFS for create, mkdir and chmod, EBUSY for rmdir
and rename (§3.2's measured table; the directory masks are read-only tmpfs mounts); masked files read zero bytes,
EROFS for write and chmod, EBUSY for unlink and rename (read-only bind mount points); the root `.env` still shows
`.env.dev`, `cfg/.env` reads empty (the mask wins over the swap); `dev/data` stays writable; on the host the data
sentinel keeps its bytes and mtime and no probe write arrives. The file-mask EBUSY/EROFS values and the
directory-mask chmod/rename values are the kernel's answers for a read-only mount point, not measured in the spec.
Written in a sandbox without podman: py_compile passes and the module skips cleanly; **unverified until the host
runs it** (`python3 -m unittest tests.integration.test_mask_errno -v`).

## 19 Nov 2026: the trusted opt-outs, `data_env` and `data_bind` (Tim)

**What.** Two project settings for the rare project whose agent the user trusts with real secrets or live data,
both `off` by default and set with `ab project add|set|init --data-env on|off` / `--data-bind on|off`:

- `data_env = on`: the env files (`.env`, `.env.*`, `*.env`; `mounts.ENV_FILES`, less the exempt `.env.dev`,
  `.env.example`, `.env.sample`, `.env.template`) anywhere in the **project root grant** are neither masked nor
  swapped, so the session sees the real ones instead of `.env.dev` at `.env`. `.netrc`, `.pgpass`, `*.pem`,
  `*.key`, `*.p12`, `*.pfx`, `*.jks`, `secrets/` and every file in a `data_ro`/`data_rw` grant (one inside the
  root included) stay masked. `grantcheck` does not report those files; the git-history check drops their names
  from both the found set and the stored acknowledgement; the gate gets `env_visible` so a bind reaching one is
  not refused as a late secret, and its cover list (from the same plan) no longer holds them.
- `data_bind = on`: `<root>/data` is visible and writable (it always was part of the root grant; what changes is
  the checks). `grantcheck`'s live-data findings and compose data binds under it do not block (secret-named files
  in it still do, and are still masked). The pre-session snapshot and the end-of-session scan leave it out, and
  the session start says `./data` is the user's to back up.

Refusals (`project.check_trust`, run by `add`/`set`/`init` before saving and by every session load): both under a
ceiling preset (lockdown and fail-closed user presets; the keys are ordered `off < on`, so the existing ceiling
rule refuses them, with a sentence saying why); both when the session would be in clone mode (a stored
`mount = clone`, or Toulmin on a git root) since a clone holds neither an untracked `.env` nor `./data`, while
`code = ro` (which forces checkout) is fine for `data_env`; `data_bind` with `code = ro` (it must be writable),
with a `data = ro-only` preset (`operate`, `analysis-offline`: data read-only by design), and with a `mask` entry
covering `./data` (`data`, `./data`), which would contradict it. Both are cleared by a preset change, as other
posture overrides are.

Each session start with either on prints `agentbox: WARNING: data_env is on for <p>: ...` / `data_bind is on ...`,
records the settings in `session.json` and the lines in the scan state, and the end-of-session report (and its
kept log) repeats them first. The session notes say which files are real and that `./data` is live and not
backed up. `ab project show` prints both, with the warning when on; the `--help` of both flags carries "only for
an agent you trust: the agent can read/print/send these secrets; masks are the safety net you are turning off".

**Why.** The user decided it (19 Nov): some projects need the agent to work against the real configuration or
the real data, and the only routes were moving them out of the grant or accepting a grant exposure, neither of
which shows the agent a masked file. This **partly reverses** 16 Oct ("`--with-secrets` dropped; masks can no
longer be turned off by any route"): that flag turned every mask off for one run and was refused by grantcheck
in every case where it acted. These are narrower (env files of the root only, never key files or data grants),
stored per project where `ab project show` shows them, refused where they cannot mean what they say, and
grantcheck agrees with them rather than refusing them. It **replaces** 6 Oct's deferred `--data-bind` contract
(mask `./data`, the user names `--data-backup <target>`): that kept the agent away from the data, which is not
what the user wants it for; `--data-backup` is not built. The 6 Oct rule that the per-session snapshot is not a
data backup stands, and is why `./data` is left out of it.

**Decided here (the brief left them open).** Env files in subdirectories of the root are unmasked too (a compose
`env_file:` in `deploy/` is the common case), not only the root's own `.env`; a data grant inside the root keeps
its masks. A swap whose target is an env file is dropped, others stay. `./data` is also skipped by the
end-of-session scan (a live service writes there, and hashing a database at every start and end is slow). The
`data = ro-only` refusal for `data_bind` was not asked for; it follows the existing rule that those presets
refuse `data_rw`.

**Not verified.** Unit tests only (`tests/unit/test_trusted_optouts.py`); no podman here. Only a host run can
show the real `.env` inside a container, a dev-tier container binding the root under `data_env`, and the
session-start and end-of-session lines in a real terminal.

## 19 Nov 2026: removed from plans: session-loosening commands, live-stack exec, the dev/data overlay (Tim)

Taken out of TODO, progress and design rather than kept as deferred: `ab allow` / `outbox` / `reload` / `resume`
(a session's posture is fixed and checked at start; settings change from the next session), the podman `exec`
tier on the live stack (the live stack is what containment protects; `observe` reads it, `dev` runs the agent's
own), and the `dev/data` -> `data` overlay (`.env.dev` covers dev config and `data_bind` covers trusted live data;
a folder bound over a masked folder would be a second owner of `./data`). The code still refuses `exec`, now
saying "not offered". Also not building yet (Tim, 19 Nov): the `data_env`/`data_bind` itest and the Codex adapter
(`@openai/codex`, a CLI, 0.170.0 on 19 Nov) stay in TODO.

## 19 Nov 2026: test_mask_errno measured on the host; masked-file writes are EACCES

`make itest` at 7f19638: 205/210, the five failures all `test_mask_errno`'s `<file>_WRITE` expectation. Writing a
masked file fails with EACCES, not the EROFS the test reasoned: the shared empty mask file's mode refuses the open
before the read-only bind is consulted. The write is refused either way; the test now pins the measured EACCES.
Every other expectation (EROFS for create/mkdir/chmod, EBUSY for rmdir/rename/unlink of a mount point, empty
listings, the swap, the host sentinel) matched. `test_step6_covers` passed 3/3 on the gate's 5xx retry.
Rerun at 32857d9: `test_mask_errno` 2/2 OK on the host, every probe as pinned. `make claude-live` PASS at 32857d9
(AB_OK, search works / fetch refused / bash works under locked egress, token in no log or state file).

## 19 Nov 2026: start steps are numbered from a plan fixed up front

Long start steps now read `agentbox: [3/7] <label> ...`, `: 17.0s`, `: done in 17.9s`, so the user sees how many
steps are left, not only the elapsed time. The numbers come from a plan (`Session.start_plan`, `progress.Steps`)
built at the top of `prepare` from the conditions the start uses (mount mode, toulmin, `do_backup`, the writable
grants; the network/sidecar step in `start_infra` is the last), and each step's number is its place in that plan
rather than a running count. Why: a running count needs the total before it is known, and revising the total
mid-start would print two different totals for one start. With the plan, a step too quick to print still uses its
number (`[1/7]` then `[3/7]` is expected), and a step that is not in the plan prints unnumbered instead of with a
wrong number; tests check the plan equals the steps that ran for a plain start, no backup, an extra `data_rw`
grant, clone mode and toulmin on. Teardown (`lifecycle.py`) and `ab deploy` (`deployrun.py`) stay unnumbered:
teardown is being reworked separately and is numbered after that lands.

## 19 Nov 2026: Toulmin's `tm` and git calls run in their own process group, every wait bounded

The 18 Nov stall (a `toulmin-build` launcher sat ~22.5 hours after its end-of-session scan, before releasing the
project lock) pointed at the window that runs `tm session end`. Suspect: `subprocess.run(timeout=)` killing only
`tm` and then waiting without a limit for pipes a grandchild of `tm` still held. Measured here on Python 3.11: it
does **not** hang (after the kill, POSIX `subprocess.run` waits for the child only, not for its pipes), so this is
not the stall's cause on that interpreter. What it did do is leave the grandchild running. `toulmin._run` and
`head_of` now go through `toulmin._bounded`: the child starts in its own session and process group with stdin
`/dev/null` (a child outside the terminal's foreground group that read the terminal would stop on SIGTTIN), a
timeout (or a signal) kills the whole group, and the wait after the kill is bounded by `GRACE` (5 s); a process that
left the group is given up on and its pipes closed. Not changed: `Podman.run`, which every podman call shares --
running podman in its own process group changes what Ctrl-C reaches, and none of the podman calls in teardown
(`ps`, `logs`, `rm`, `network rm`) leaves a process behind. Tests: `tests/unit/test_toulmin.py` `NoUnboundedWaits`.

## 19 Nov 2026: teardown frees the project as soon as nothing of the session runs

Before, teardown released the project lock last: after the end-of-session scan (14.5 minutes on the 18 Nov tree),
the scan summary on the terminal, and `tm session end`. Anything that stalled in that stretch held the project: on
18 Nov a launcher sat there ~22.5 hours and the next `ab session start` was refused with "is running". Now
`lifecycle.teardown` runs: (1) stop the service and gate, keep the logs, remove the containers, pods, volumes and
networks; (2) the bookkeeping that touches what the project's next session uses; (3) mark the session `released`
and free the lock; (4) `tm session end`, the grant scan, the run dir.

**What a new session started during (4) shares with the old teardown, and why each is safe:**
- *The agent state dir and the inbox.* The inbox report (provenance for new items, the per-session harvest), the
  agent-state part of the scan (memory, instructions, settings, diffed against the start) and the removal of the
  Toulmin MCP entry from the per-project `.claude.json` all run in (2), before the release. Read after it, the next
  session's items and memory edits would be reported as this one's; removed after it, the `toulmin` MCP entry the
  next session adds under the same name would be taken away. All three are small.
- *The grants.* The grant scan reads the project tree in (4), so it can see the new session's first changes. That
  is the price of not holding the project for the scan; the report leads with a note naming the session that took
  the lock after the release, and when. In clone mode each session has its own clone, so nothing is shared.
- *Session ids and run dir.* `Session.reserve_name` skips a number whose run dir exists (`mkdir` with
  `FileExistsError`), and the run dir is removed last, so a new session gets `-2` while `-1` is still being torn
  down. The kept logs are named by session and start time. The lockdown preset's ephemeral state and inbox are per
  session.
- *Liveness.* The launcher's pid stays alive through its own teardown, so `session.json` alone would keep calling
  the session "running", and `take_project_lock`'s backstop (a live session with no lock) would refuse the new
  start. The teardown writes `stopping.json` in the run dir (its own pid and start time, the step, `released`).
  `sessions()` reads a released session as not alive by its launcher; `session_is_alive` answers `stopping` while
  the teardown's process is alive, so `gc` never reaps a session whose end is still being written;
  `live_session_of` (attach, kill by project name, the backstop, `ab screen`) skips a released session; and
  `ab project clean` keeps the clone of any session still in use (`sessions_in_use`), since the scan reads it. The
  marker is written `released` before the lock is removed, so no reader sees the lock free and the session live.
- *Toulmin.* `tm session end` and stopping `tm session serve` run after the release. Each `tm session start` gets its
  own session id, token and socket, so the new session's Toulmin session is a different one. Unverified against
  real `tm`: whether two serve children of one project can overlap for the seconds between the two.

`project_is_live` (the guard on registry edits) is unchanged and still counts the launcher's pid: an edit waits
for the teardown to finish. Tests: `tests/unit/test_teardown.py` `TheProjectIsFreeBeforeTheScan`.

## 19 Nov 2026: teardown's output comes last, through a thread of its own

The 18 Nov launcher went quiet right after writing its scan report (12:36:53), in the stretch whose next act was
writing the scan summary to the terminal, with SIGINT/SIGTERM/SIGHUP ignored by the shielded teardown. A terminal
write blocks for as long as the terminal does not read: output paused (XOFF), or an SSH session whose client went to
sleep with the connection still up -- the session then ended "minutes" after the user came back the next morning,
with no reap message, which fits a write that finally went through. This is the likeliest reading; it cannot be
proven from the logs. Two changes: (1) the scan's lines (its summary, the inbox count, its warnings) are collected
and shown only after the lock release, `tm session end` and the run dir's removal; the summary is in the kept scan
log as before. (2) Every teardown line -- the progress steps included -- is queued to a daemon writer thread
(`lifecycle._Outbox`), so the bookkeeping never waits on the terminal; teardown's one wait for it is at the very end,
bounded by `OUTPUT_DRAIN` (10 s). A launcher whose terminal stays blocked may still sit in its exit, but by then
nothing of the session is held. Tests: `tests/unit/test_teardown.py` `BookkeepingBeforeOutput`.

## 19 Nov 2026: a session being torn down says so ("stopping")

The 19 Nov morning was "wait a minute" or "stuck" with no way to tell: `ab session start` said the project "is
running", `ab session attach` that the agent "may be starting, or it may have exited". The teardown marker
(`stopping.json`: the tearing-down process's pid and start time, when it began, the current step and since when,
`released`) now answers it. `ab session ls` shows the state `stopping` and `stopping since HH:MM: <step>, N min`;
`ab session attach` says `session X of P is shutting down since HH:MM (<step>, N min); there is nothing to attach
to`, also for a released session (which no longer counts as the project's live one); a refused `ab session start`
says `P is shutting down (<step>, N min; session X)` and names `ab session kill`; the registry-edit guard
(`project_is_live`) says `session X is shutting down (...)`. A marker whose process is gone means the teardown died:
the session reads as dead and `gc` finishes it. `ab session kill` on a stopping session SIGKILLs the process the
marker names (pid and start time checked; teardown ignores SIGTERM, so nothing gentler reaches it) and then runs the
teardown itself; the steps are idempotent (a log or scan report already kept is not rewritten, inbox provenance
keeps its first record). Tests: `tests/unit/test_teardown.py` `SaysItIsShuttingDown`.

## 19 Nov 2026: the work after the release has a time limit (30 min)

`tm session end` and the grant scan, the two steps after the project lock is released, share one limit,
`lifecycle.END_LIMIT` (30 minutes; `teardown(limit=)` for tests). A module constant rather than a setting: nothing
waits on these steps any more, so the limit only decides when a launcher gives up on a report, and no one has
needed to tune it. Each step runs in a daemon thread and teardown waits for it until the deadline; one still
running is left behind (it ends with the process), the warning names it and the steps it skipped, and the run dir
is removed regardless. The scan runs in-process and cannot be interrupted, so "bounded" means teardown stops waiting
for it, not that it stops: by then the lock is free and nothing of the session runs, so a slow scan holds nothing.
Its inputs (the scan state, the start snapshot) are read before the release, so removing the run dir under a scan
left behind takes nothing from it; its report is written only if it finishes before the process exits (a launcher
exiting mid-write can leave a partial report under the session's own name). The Toulmin end goes first: it is
bounded by its own timeouts (about two minutes at worst) and Toulmin needs it, while the scan only informs. 14.5
minutes was the longest scan seen (18 Nov), so 30 is not expected to cut a real one. Tests:
`tests/unit/test_teardown.py` `TheWorkAfterTheReleaseIsBounded`.

## 19 Nov 2026: the toulmin-build "ls dead, lock alive" inconsistency: no cause found in the code

On 18 Nov evening `ab session ls` showed the stalled session `dead` (0c/0n); on 19 Nov morning the project lock's
holder, pid 2227814 with a matching start time, counted as alive, and `ab session attach` called the session "alive
but its agent container is not running" -- which needs `session_is_alive` true, i.e. `_alive(session.json)` true in
that process. Read in the code, and ruled out:
- *Different predicates.* `liveness._alive` (session.json) and `sessionlock.lock_holder_state` (the lock) do the same
  thing: pid > 0, `/proc/<pid>/stat` field 22 equal to the recorded `pid_start`. Both records are written by the same
  launcher with `_start_time(os.getpid())` (`Session._write_meta`, `projectlock.acquire` from `take_project_lock`),
  and `_start_time`'s parse (`rsplit(")")`, index 19) is right for a command name holding `)` or spaces.
- *A rewrite with another pid.* Only `Session._write_meta` and `Deploy.write_meta` write a `session.json`; a deploy's
  run dir is `<prefix>deploy-<project>`, never a session's. `note_session` rewrites the lock keeping its pid.
  `attach`, `ab screen`, `kill`, `gc`, `ls` write neither. `reserve_name` never reuses an existing run dir.
- *A torn or missing session.json.* Written atomically (fresh temp, rename); removed only in the run-dir cleanup at
  the very end of teardown, after the lock release, so it was present all through the stall. An unreadable one
  would show `?` as the project.
- *pid_start drift.* Field 22 is fixed for a process's life; there is no change to these functions since 16 Nov
  (`git log -S pid_start`).
So the code gives the same answer from both records for one process at one time. What is left is outside it, all
Guessing: an `ab session ls` run where `/proc` does not show the launcher (another PID namespace -- a containerised
or sandboxed terminal -- or a `/proc` mounted with `hidepid`), or the row read being another run dir of the same
project. Not fixed, since nothing was found to fix; the `stopping` marker removes the ambiguity for this case from
now on: a session in teardown shows `stopping since HH:MM: <step>`, by the teardown's own pid, never `dead`/`running`.
On the host, `ls -la $XDG_RUNTIME_DIR/agentbox/sessions/` and `cat /proc/<pid>/stat` from the same shell as
`ab session ls` would settle it if it recurs.

Also recorded from the same incident: suspect A (a `tm` grandchild holding pipes) cannot stall `subprocess.run` on
Python 3.11 (measured; see the first 19 Nov teardown entry). The stall's likeliest cause is a terminal write that
blocked (suspect B), which the writer thread and the output-last order now take out of the bookkeeping.

## 19 Nov 2026: teardown steps are numbered too

After the teardown rework merged, `lifecycle._teardown` numbers its three long steps with the same `progress.Steps`
(keeping the logs, removing the containers and networks, the end-of-session scan): `[n/3]`, or `[n/2]` when the
session recorded no scan state. `LongStepsSayWhatTheyDo` pins it. `ab deploy`'s one step stays unnumbered (`[1/1]`
says nothing).

## 19 Nov 2026: host run at cfdee1f (teardown rework, step numbering)

`make itest` 210/210 OK, including `test_mask_errno`, `test_step6_covers`, `test_lock` (SIGHUP/SIGKILL cases on the
reworked teardown) and `test_toulmin`; the start lines printed `[6/6]`/`[7/7]` as planned. `make claude-live` PASS at
cfdee1f. Seen in passing: agentbox.slice at 4270-4291 MB of its 4400 MB cap during the run (two long-lived user
sessions plus the itest's), which the launcher warned about. Still unconfirmed on the host: a real stopping state
in `ab session ls`, the 30-minute limit against a real large scan, a paused terminal during teardown.

## 19 Nov 2026: data_env / data_bind checked by hand on the host; pinned by test_trusted_optouts

A scratch project with `--data-env on --data-bind on` (preset python), from inside a shell session: `.env` was the
real file, `.netrc` and `tls/server.key` read 0 bytes, `./data` read and took a write that reached the host; the two
WARNING lines printed at start, `ab project show` carried them, the end-of-session report opened with them, and the
backup step said `./data` is not in the snapshot. `tests/integration/test_trusted_optouts.py` pins exactly that, plus
`sub/.env` real, `secrets/` empty, no `data/` file in the snapshot, and a control project with both off (swap applies,
no warnings). Written from the host run; the itest itself is unverified until the next `make itest`.
`test_trusted_optouts` 3/3 OK on the host at a684a94 (both-on and control cases as pinned).


## 19 Nov 2026: the start's tree work reads each directory once (mounts.Tree)

Measured on the host the same day: `ab project check toulmin-build` (about 22k directories, 200k+ files) under
cProfile took 63.8 s (17.9 s for the same step in a real start, without the profiler). `grantcheck.preflight` was
all of it: `mounts.plan` 44.8 s (`find_git_dirs` 32.8 s, most of it the first walk paying the cold dentry cache;
`hardlink_masks` 8.8 s; `secret_mounts` 3.0 s) and `grantcheck.scan` 18.8 s (`posix.lstat` 10.0 s over 820k calls,
`is_covered` 5.4 s: a `realpath` per directory and 3M `inside` calls). os.walk resumed 874,655 times over 88,328
directory visits: the same tree walked about four times (`find_git_dirs`, `secret_mounts`' and `hardlink_masks'`
`_walk`, the scan), each adding an `islink` per subdirectory (and os.walk its own), the scan a `realpath` and one or
two lstats per directory. Narrowing the scan's per-file lstat (the earlier TODO idea) would have saved about 15% and
dropped the foreign-owner warning, which stays (the user's decision: it catches container-written data in the grant).

What changed, with no result changed:
- `mounts.Tree` holds one `os.scandir` listing per directory, read on first request: os.walk's split of the entries
  (`is_dir()` following links, in scandir order) plus the symlink names from d_type. `Tree.walk` is
  `os.walk(top, topdown=True, followlinks=False, onerror=...)` over those listings: same triples, same order, same
  in-place pruning, an unlistable directory skipped (and passed to `onerror`) the same way. `mounts.plan` makes one
  and every walk in it uses it (`find_git_dirs` and its `modules/` walk, `_walk` for the secret, project and hard-link
  masks and the compose covers, `hardlink_masks`' walk of cover dirs); the plan carries it (`Plan.tree`, not part of
  the plan's value) and `grantcheck.preflight` hands it to `scan`, then drops it from the plan so a session does not
  keep it and nothing later walks a stale snapshot. A per-directory cache rather than one up-front index: each
  consumer keeps its own skip rules unchanged (the scan enters `.git`, covered dirs excepted, and ignores `mask_skip`;
  the plan's walks do the reverse), nothing is read that no consumer enters (`node_modules`), and a directory two
  consumers visit is one listing, so they cannot see different trees. Callers without a tree (`historysecrets`, tests)
  get a fresh one.
- Gone per directory: the repeated scandirs, every `islink` (consumers' and os.walk's), the scan's `realpath` (it
  realpaths the grant once; a directory the walk reaches has no symlink below the grant, so when the grant is already
  real its path is its realpath; otherwise it falls back to the old `realpath`), the scan's second lstat for a
  foreign-owned directory, the scan's `isdir(.git)` where the listing has no `.git`, and `_is_git_dir`'s first stat
  where the listing has no `HEAD` (`isfile(HEAD)` can only be true for a listed non-directory). Kept: the scan's one
  lstat per file (uid, size, mode), including symlinks (a directory that can be listed but not entered must still warn
  per file), and `hardlink_masks`' per-file lstat when a covered file has other links (it runs `os.lstat`, so its
  fail-closed test still injects there).
- `grantcheck.is_covered` is `any(inside(p, c) for c in covered)` answered with set lookups: `p` itself, then `p` cut
  before each `/`, against the covers less a trailing `/` (so a `/` cover still covers everything).
- `tests/unit/test_walk_equivalence.py` keeps the old functions verbatim (`old_` names) and asserts identical
  results on a tree built to hit every skip rule (listed in its docstring) for `find_git_dirs`, `secret_mounts`,
  `user_masks`, `compose_overlays`, `hardlink_masks`, eight `mounts.plan` configurations, `scan` (with the plan's tree
  and a fresh one, with `env_ok`/`data_ok`, with every directory foreign-owned, from a grant named through a symlink or
  with a trailing slash, odd cover lists), `preflight` with and without a plan, and identical refusals (an unreadable
  `.git` file, a listable-but-not-enterable directory). Five deliberate mutations of the new code each fail it.

Timing in an agentbox session (a slow overlay filesystem: about 90 us per lstat), plan + scan as `preflight` runs
them, on a generated repo of 21,489 files in 1,725 directories, warm cache, median of 7 runs after one warm-up, two
rounds: before 5.27 s / 5.33 s, after 2.72 s / 2.69 s. Syscalls per run (cProfile counts): lstat 43,896 -> 23,312,
stat 3,193 -> 16, scandir 4,636 -> 1,723. What is left is mostly the scan's per-file lstat. Re-measure toulmin-build
on the host (run it twice; the first pays the cold cache):

    cd ~/repos/agentbox-dev/agentbox && PYTHONPATH=$PWD python3 -c "import time; from agentbox import cli; t=time.time(); rc=cli.main(['project','check','toulmin-build']); print(f'rc={rc} elapsed {time.time()-t:.1f}s')"

No change to the spec's behaviour; design.md's Filesystem policy now says the plan and the scan share the listings.

## 19 Nov 2026: linked worktrees' git dirs and config.worktree are covered

Found while making the start's walk shared (that change kept behaviour, so it was not fixed there). `_is_git_dir`
wants objects/ and refs/, which a linked worktree's own git dir (`.git/worktrees/<name>`) does not have, so
`find_git_dirs` skipped it and its `config.worktree` stayed writable. And for every repo, a `config.worktree` that did
not exist yet was not covered, so a session could create one. Git reads those files only with
`extensions.worktreeConfig` on (set in the main config, which is covered), where a `core.hooksPath` in them runs on
the owner's next git command. Now `_is_worktree_git_dir` (HEAD, commondir, gitdir) counts for the covers, such a dir
gets no hooks/ of its own (git uses the common one; nothing is created in the owner's `.git/worktrees/`), and when
the common config has the extension on (or cannot be read: covering a file git ignores costs nothing) a missing
`config.worktree` is created empty and covered. `tests/unit/test_worktree_covers.py` (four failing before, real
`git worktree add`); `test_walk_equivalence`'s reference copy of the old `find_git_dirs` takes the same one change.

## 19 Nov 2026: host run at 97c3ed5 (shared walk, worktree covers)

`make itest` 213/213 OK (now including `test_trusted_optouts`). `ab project check toulmin-build` timed on the host
after the shared walk: 8.2 s on the first run, 6.5 s on the second; the same work took 17.9 s inside that morning's
session start (not the same command, and cache state unknown, so read it as roughly 2-3x, which matches the 2x
measured in the sandbox). Teardown printed `[2/3] removing the session's containers and networks`, as numbered.

## 19 Nov 2026: the Pi profile mirrors the OMP profile; TODO.md rewritten

Tim: Pi gets the same skills and plugins as OMP. `agentbox-profile-pi` (e29be29) now has every OMP-profile skill
byte-identical (`mags-manifest-design` added), the OMP profile's four npm packages at the same pins (each a native Pi
package: a `pi` manifest, `@earendil-works/pi-*` and `typebox` peers, which Pi supplies), and EGM as a `[[repo]]` at
the OMP marketplace ref (its root `skills/` is the only thing Pi loads from it; its reviewer sub-agents have no Pi
equivalent). Left out, with the reason in the file: pi-session-stats and pi-content-audit, OMP-only extensions.
`ab profile install pi` therefore has something to install; unverified until the host runs it.
TODO.md rewritten: sections renumbered (ready-to-build is §3, deferred §4), stale "unverified" rows updated,
the watch list trimmed to what is live, the closed list cut to 13 Nov onward (older rows stay here).

## 19 Nov 2026: the Pi packages install on the host

`ab profile install pi` against localhost/agentbox-pi:latest (1.5.2): 4 npm packages at the OMP pins and the EGM
checkout at 464db031e7dd, lockfile written. All three profile repos pushed and deployed with the shared `learn-repo`
skill. Still to see: a Pi session loading the packages from the read-only tree without warnings.
Pi session check on the host (scratch project, profile 9550188): `profile pi b497e0d801a69a0d` loaded; the read-only
tree held the four npm packages and `git/egm`, settings.json listed their five paths, `pi list` showed all five with
no errors, and `~/.pi/agent/skills` held the five profile skills. Asked through OpenRouter, Pi listed pi-lens's and
pi-rules's skills and pi-lens's five tools (ast_grep_search/replace/outline, lsp_navigation, lens_diagnostic_mark),
so the extensions load from the read-only mount. The `egm-*` skills and four of the profile skills were not in its
list because each sets `disable-model-invocation: true` (checked in all 7 EGM SKILL.md files): they are reachable as
`/skill:<name>`, by design. The session also noted the Pi profile's Containerfile has no built layer (`ab image build
pi`, optional).

## 19 Nov 2026: shared skills move to agentbox-skills, consumed as a pinned plugin (Tim)

Five skills were byte-identical in all three profile repos. They now live in a fifth sibling repo,
`agentbox-skills` (AgentBox-Skills on GitHub), with three new ones (`full-review`, `handoff`,
`characterization-tests`) and eight vendored third-party skills (superpowers: systematic-debugging,
verification-before-completion, test-driven-development; anthropics/skills: skill-creator, webapp-testing; Trail of
Bits: differential-review, insecure-defaults, supply-chain-risk-auditor), each pinned to a commit with its licence
and notes in its THIRD_PARTY.md. Each profile's `plugins.toml` installs it like EGM: `[[plugin]]
agentbox@agentbox-skills` for Claude and OMP, a `[[repo]]` for Pi. No launcher change: the catalog shape was checked
against `plugins.load` and the Claude install-time catalog check. In Claude the skills are namespaced
(`/agentbox:<skill>`); OMP and Pi keep `/skill:<skill>`. Known limits recorded there: webapp-testing needs
Playwright (in no image), supply-chain-risk-auditor's registry lookups are outside `packages` egress, skill-creator's
eval scripts call `claude -p`, insecure-defaults is the last skill version upstream before it became a command, and
differential-review's method checks out the baseline commit in the working tree (do not let it).

## 19 Nov 2026: Playwright in agentbox-base, opt-in; `python` in every image

- **What:** `images/base/Containerfile` has two stages. `core` is the base as it was, plus `python-is-python3`
  (so `python` exists in every agent image, not only OMP's, which dropped its own copy). `playwright` builds on
  it: the Python `playwright` package 1.65.2 (`images/base/requirements-playwright.txt`, `--require-hashes`, with
  `greenlet` 3.5.6), Playwright's `chromium-headless-shell` 159.0.8154.6 (revision 1255) unpacked into
  `/opt/ms-playwright` (`ENV PLAYWRIGHT_BROWSERS_PATH`), its libraries and fonts by `playwright install-deps
  chromium` (apt). `make base-image` targets `playwright` when `PLAYWRIGHT=1`, else `core`; `PLAYWRIGHT`
  defaults to the new agentbox.toml key `image_playwright` (boolean, default false), read by
  `python3 -m agentbox.imageopts playwright`, and the make command line overrides it. Label
  `agentbox.playwright` = the version, or `none`. The session notes describe Playwright only when the image's
  label has a version; `ab project selftest` launches headless Chromium in the probe (PASS/FAIL), or SKIPs with
  "not installed (image_playwright = false)" (or, if the key is true but the image lacks it, how to rebuild).
- **Why opt-in:** the user builds web apps and the shared `webapp-testing` skill needs the Python API and a
  Chromium; not every agentbox user does, and it costs every agent image roughly **500-600 MB** (estimate: the
  installed package measured 165 MB, mostly its bundled node; the headless shell and the apt libraries/fonts
  are guesses from typical sizes, a few hundred MB together -- the host build gives the real number). The
  key lives in agentbox.toml so the choice survives the next `make base-image`; a one-off `PLAYWRIGHT=1`
  would be silently dropped by the next rebuild.
- **Why not `playwright install --with-deps chromium`:** Playwright verifies no checksum on what it downloads
  (none in 1.65.2's registry/download code), and the base's rule is that nothing is downloaded without one.
  The zip it would fetch (`https://cdn.playwright.dev/builds/cft/<version>/linux64/chrome-headless-shell-linux64.zip`,
  confirmed with `playwright install --dry-run --only-shell chromium`) comes in by `ADD --checksum`, which can
  only be unconditional, hence a stage that `--target core` never reaches. No checksum is published and the
  CDN is outside the session's egress, so `PLAYWRIGHT_SHELL_SHA256` is empty in the Makefile until the host
  takes it once (`make base-image` refuses `PLAYWRIGHT=1` without it and prints the command). This is
  trust-on-first-use for the first pin; every later build is held to it.
- **Why the headless shell only:** a headless launch without `channel` uses `chromium-headless-shell` and
  nothing else (`getExecutableName` in 1.65.2), sessions have no display, and the full Chromium would roughly
  double the browser's size for `channel="chromium"` alone. Not installed either: Firefox, WebKit and
  Playwright's ffmpeg (so `record_video` does not work).
- **Why Python only, no Node `playwright` package:** the skill and agents' scripts use the Python API; the
  Python package already carries the Node driver, and a second install would be a second copy to keep pinned
  for no caller. Add it in a personal layer if a project needs `@playwright/test`.
- **Runtime, checked in 1.65.2's source, nothing weakened:** Playwright passes `--no-sandbox` unless
  `chromiumSandbox: true` (the default is off), so Chromium needs no user namespaces or capabilities under
  `--cap-drop=ALL` and no-new-privileges; it always passes `--disable-dev-shm-usage`, so the small `/dev/shm`
  does not matter (it uses /tmp, a tmpfs); `--init` (already set) reaps its children. With no `proxy` option
  it adds no proxy flag, so Chromium follows the session's proxy variables, and loopback is never proxied. Its
  `DEPENDENCIES_VALIDATED` marker is written at build time; a failed write at runtime is ignored by
  Playwright. Unverified until the host runs the build and `tests.integration.test_playwright`.
The headless shell's checksum, taken on the host on 19 Nov (Playwright publishes none and its CDN is outside the
sandbox's egress): `PLAYWRIGHT_SHELL_SHA256 = 77a6442fd3c8acd3bef9e1067fc26f5ef464277d22f0e8cb58dc3e4077a3e458` for
chrome-headless-shell 159.0.8154.6 linux64.
Host build on 19 Nov with `image_playwright = true`: base and all three agent images rebuilt, `agentbox.playwright`
= 1.65.2 on agentbox-claude, and `tests.integration.test_playwright` 2/2: headless Chromium 159.0.8154.6
(`HeadlessChrome/159.0.8154.6`) loaded a page served by `python3 -m http.server` inside a session and read its
title, and the selftest line is PASS. Python 3.11.2 answers as `python` in the Claude image.

## 19 Nov 2026: install scripts wait for their proxy's name, and say what they saw

`ab profile install omp` failed 4 of 4 on 19 Nov with `Could not resolve proxy: ab-install-omp-proxy` on its first
git clone, while the Claude and Pi installs (same network and proxy code) succeeded, the OMP image resolved a
container name like the others in a bare test, and `ab profile install omp --resolve` reached GitHub through the
same proxy. The two runs differ only in the tree mount and the working directory, neither of which touches
name resolution; no cause was found by reading. Every install script (and `--resolve`) now starts with
`Install.proxy_wait`: up to 30 s for `getent hosts <proxy>`, then exit 97 with resolv.conf and /etc/hosts; it also
prints the proxy's address and `HTTPS_PROXY`, which the failure output carries. Either a late name is ridden out
(and said), or the next failure says what the container saw. `tests/unit/test_install_proxy_wait.py`.
Host run with the wait (19 Nov): the name did not resolve for 30 s; the container's resolver was the install
network's DNS (its gateway) and its own entry was in /etc/hosts. So the proxy is not registered on that network by
the time the install container runs, though `_wait_proxy` had seen squid ready. A failed install now also reports,
read on the host before teardown (`Install.diagnose`): the proxy's state, exit code and OOM flag, its last 15 log
lines, and the containers on the install network. (Noted in passing: podman copies the host's /etc/hosts into
containers, so LAN host names are visible in a session though their addresses are refused.)

## 20 Nov 2026: the OMP install failure was a stale aardvark-dns record; installs get per-run names

The diagnostics found it: `/run/user/<uid>/containers/networks/aardvark-dns/ab-install-omp-int%int` was left from an
install on 19 Nov at 19:04 (gateway 10.89.9.1, a container long gone at 10.89.9.3), with no such network present.
Every later OMP install created a network of the same name on another subnet, and the container's resolver
(the new gateway) never answered for the proxy. Claude's and Pi's install networks had no stale record, hence
only OMP. (Why `--resolve` still worked is not explained.) Fix: each `Install` now names its container, proxy and
networks `<prefix>install-<agent>-<6 hex>`, as sessions already have per-session names, so a leftover record can
never be reused. The stale file is removed by the user (podman's runtime state; not agentbox's to delete).
`tests/unit/test_install_unique_names.py`; two older installer tests now find the run's names from the calls.
After the stale record was removed (20 Nov), `ab profile install omp` installed: 2 marketplace plugins (egm,
agentbox-skills) and 6 npm entries (the four Pi packages and the two OMP extensions), so all three agents now get
the shared skills from agentbox-skills.

## 20 Nov 2026: OMP sessions keep web search and page fetches off third-party services

A read of OMP 18.13.3 (the image pin) found its default web search chain is `web/parallel, web/hosted, web/exa,
web/firecrawl, web/searxng, web/startpage, web/duckduckgo, web/ecosia, web/google, web/mojeek, web/public`
(`pi-catalog` `rules.json`): with no API key the first is Parallel's public MCP endpoint, sent the query plus the
session id and model name (`web/search/providers/parallel.ts`). The fetch tool's `auto` reader can fall back to
`r.jina.ai`. The `providers.webKeyless` switch upstream added later (18.22.1) does not exist at this pin. Inside a
`packages` session the egress allowlist refuses all of these hosts already; the overlay makes it hold in `open`
mode too, and makes failed requests to them stop.

Every OMP session now gets a read-only overlay, `~/.omp/agentbox-privacy.yml`, first in `PI_CONFIG_FILES`:
`modelRoles.web: web/hosted` with an empty `retry.fallbackChains.web` (search is the session model's own; a model
without search gets an error instead of a third-party engine) and `providers.fetch: native`. Checked by running
OMP 18.13.3's own `Settings` and `resolveRoleChain` under Bun on the exact text: the chain becomes `web/hosted`
alone and fetch `native`; a later overlay wins key by key (so Tim's `config.yml`, listed after, can override one
value on purpose); `agent/config.yml`, which a session can write, cannot; and a listed file that is missing makes
OMP's settings load fail, so only mounted files are listed. Not covered: not run in a live session.
`tests/unit/test_omp.py` (`test_privacy_overlay_keeps_web_search_and_fetch_off_third_party_services`).

## 20 Nov 2026: pi-lens installs nothing at runtime

pi-lens 4.4.9 (in the OMP and Pi profiles) installs linters and language servers when a session first needs them,
and refreshes them in the background. Its archive downloads are checked against sha256s pinned in the package,
but its npm, pip, pipx and gem installs take the latest version with nothing pinned: code nobody reviewed, run in
the session. Every OMP and Pi session now sets `PI_LENS_DISABLE_TOOL_INSTALL=1` (which also runs its `npx` calls
with `npm_config_offline`), `PI_LENS_DISABLE_LSP_INSTALL=1` and `PI_LENS_DISABLE_TOOL_REFRESH=1` (read from its
`dist/index.js`). The cost: a language whose server or linter is not in the image gets no pi-lens checks; the fix
for one Tim wants is to add the tool to the image, at a pin. Nothing in pi-lens sends code or prompts anywhere (no
POST in the package); its downloads come from GitHub, unpkg and `semgrep.dev` (a rule pack).

## 20 Nov 2026: Pi packages can live in the Pi profile

Tim, 20 Nov: pi-essentials (Pi's example extensions with local changes, and agentbox-specific agents) is only
ever used with agentbox, so it belongs in the Pi profile rather than in a repository of its own that the profile
pins by sha. `packages` is now a profile item (hashed and snapshotted like `skills/`); the Pi adapter mounts the
session's snapshot of it read-only at `~/.pi/profile-packages` and lists each `packages/<name>/` that has a
`package.json` in the generated settings.json after the installed tree's packages. Not the alternative of
mounting it over `agent/extensions`: that path stays covered empty, so nothing a session can write is ever a load
path, and a package (with its manifest's themes) loads as Pi loads any package. Also not a `[[repo]]` pointing at
the profile repository itself, which would need two commits per change (the change, then its own sha). The
snapshot's existing refusal of symlinks keeps a `node_modules` out of the session: the package's tests and their
dependencies stay in the profile's `tests/`. `tests/unit/test_pi_packages.py` (`ProfilePackages`).
Later the same day Tim dropped pi-lens from both profiles (their decisions.md): with installs off and no tools in
the images, little of it worked. The three variables stay set, so it can come back alongside pinned tools.

## 22 Nov 2026: the whole-repo review of 21 Nov, fixed

`docs/reviews/2026-11-21-whole-verified.md` re-checked the 21 Nov review against the code and this log: 28 of
29 findings held (#3 did not: the gate checks the build query after `rewrite_build`, so it reads the build args
podman gets), with severities set against the threat model. Each fix below has a unit test that failed before it;
the test-only items were proved by breaking the code they pin. Four branches, merged 22 Nov (`wt-r21-gate`,
`wt-r21-core`, `wt-r21-deploy`, `wt-r21-docs`).

**Gate (behaviour changes).**
- A Containerfile is read as the builders read it: comment and blank lines inside a line continuation are skipped
  (#1); for `FROM`, the last global `ARG` default wins, a build arg counts only when an `ARG` declares it, a
  stage's own `ARG`s do not reach later `FROM`s, a stage sees a global `ARG` only when it re-declares it, and
  `ENV` overrides `ARG` and carries over from a base stage (#2). buildah gives a stage the `ARG`s of the stage
  it builds from and buildkit does not; where the two readings differ the gate checks both (read in
  `openshift/imagebuilder`, not run). Platform `ARG`s and the expansion forms `${X:+}`, `${X-}`, `${X?}` are
  refused as unresolvable, per the 1 Oct allowlist rule; they used to read as docker.io names. Open: an `ENV` set by a base
  image's own config is unknown to the gate, so `${X:-alpine}` takes the default.
- A Containerfile over 1 MiB is refused instead of read in part (#19).
- Chunked bodies: plain hex sizes only, extensions only right after the size, and the CRLF after each chunk is
  checked; anything else is refused (nit). No desync was found before; this only makes the framing strict.
- Method and header names must match the token pattern whole (`fullmatch`; a trailing newline passed) (#18).
- `rewrite_build` reads `buildargs` in any letter case, last one wins, so the forwarded args are the client's
  whatever the spelling. Not a security fix: before, a mixed-case key was dropped from both the check and the
  forwarded query (checked on 4df35d1).

**Hardening audit.** The last argument is the image and nothing bare may come before it (#17). A required flag
must win: a second, different value of `--cap-drop`, `--read-only`, `--http-proxy` or `--read-only-tmpfs` is
refused, as are `--pids-limit` below 1, a negative `--oom-score-adj`, a `--memory-swap` other than `--memory`,
and `--user`, `--oom-kill-disable`, `--runtime`, `--cgroups`, `--annotation=run.oci.*` (#16).
`--read-only-tmpfs=false` is now required. The session and deploy limits for gate-spawned containers are one
constant, `hardening.GATE_LIMITS` (the 4 GiB/4096 rule of 1 Oct, step 5 audit; #29).

**Mounts, grantcheck, scan.**
- A relative `core.hooksPath` resolves against the checkout the git dir belongs to (separate git dir, submodule,
  linked worktree), in the plan and in grantcheck (#4).
- A symlinked git config is a grantcheck finding, not a cover: like the other configs agentbox cannot cover, it
  refuses the session until fixed or accepted (#5).
- Config escapes are checked for every git dir the plan finds, bare repos and `.git/modules/*` included, on the
  shared Tree (no extra walk) (#6). **Existing projects can get new findings** from this and from #4/#5.
- A `data_ro` grant inside the read-write root is left out of the root's walks and keeps its own masks; nothing
  is created or bound writable inside it (#7).
- A project mask under a symlinked parent that leaves the grant is skipped with a note (#27c). Not fixed: the
  same lexical gap for a `core.hooksPath` target with such a parent, where `prepare` makes the directory before
  the audit's realpath check refuses the bind.
- The commit scan drops start refs whose objects are gone and checks git's return codes; if git still fails the
  report says the commits were not scanned instead of "0" (#8). Patch text is split on `\n` only (#27a).
- SIGTERM and SIGHUP during `Session.prepare` tear down like Ctrl-C (#27d).
- W1 (the scan's snapshot and report walk the grants outside the shared Tree): kept as it is; design.md:197 now
  says so. Merging the two snapshot walks was not worth a change to the secret scan.

**Deploy, project, config.**
- The deploy review diffs with `--text`, shows `.gitattributes` with the key files, and reads `--name-status -z`
  (#9, #26). The selftest's backup check wants this session's exact snapshot (#26).
- One compose order everywhere: `mounts.COMPOSE_FILES`, `compose.yaml` first as design.md says; deploycheck keeps
  its own copy (it is copied alone into sessions) and a test pins the two (#12). The repo root bind `.:/app` is
  no longer "not committed" (#11).
- A Toulmin `must_not_mount` glob with a mid-path wildcard refuses any source under its literal prefix; trailing
  globs are unchanged (#10).
- Registry edits (`add`, `set`, `rm`, the `accept-*` commands, the deploy's two writes) hold a lock on
  `projects.toml.lock`, and each save uses its own temp file (#20). A command waiting at a prompt holds the lock;
  a concurrent one prints that it is waiting. Unusual keys are quoted in `dump`.
- Names and numbers match whole (`fullmatch`, `[0-9]`) in the registry, keys and project keys (#18).
- Hand-edited registry and config values of the wrong type are refused naming the key; size and count settings
  with string defaults still take a number (#22). Provider names that map to one `AB_KEY_` variable are refused at
  `ab keys set` and when keys load (`ab keys ls` errors until one is removed).
- `--resolve` gets per-run names like an install (the 20 Nov fix, which it had missed); a marketplace is cloned
  and added once per install, and one marketplace with two sources or refs is refused (#24).
- The clone cleanup of `ab project add --reviews` no longer deletes a registered reviewer's root; `ab project
  init --reviews` is refused, it never worked (#21).
- miniyaml reads an empty `-` item as null (#27b). `ab keys rotate` offers only `claude` (nit). The `--data-env`
  help lists come from `mounts` (nit).

**Adapters, images, docs.** A non-object `projects` (or project entry) in Claude's state is reset with a
warning, and a directory a session left at a state file is removed, as symlinks already were (#23). The OMP image
installs with `--ignore-scripts`: of the 179 packages in its tree, the install scripts are `onnxruntime-node`'s
(downloads CUDA providers from NuGet, unpinned; the CPU binary is in the tarball) and `protobufjs`'s (prints a
warning); none is needed, read from the scripts, **not built** (#25: unverified until `make omp-image` and `make
omp-live` on the host). The Claude image is unchanged (its postinstall places the binary). The README, CLAUDE.md,
INSTALL.md, RUNTIME.md, progress.md, TODO.md and design.md's command table now match the code (#15, #29); restart
`always` is the intended policy (18 Nov), the doc was wrong. The Makefile version-label check fails on an empty
label (nit).

## 30 Nov 2026: the 23 Nov review's launcher findings (gate, mounts, scan, grantcheck, docs)

The review of 701065e..51151d8 (23 Nov) found gaps in the 22 Nov fixes. Each behavioural fix has a unit test that
failed before it.

**Gate: ARG scoping (#1, #2, #3, #7).** Read against `openshift/imagebuilder` v1.2.19 (the version podman 5.7.0
vendors; read, not run). The eight proxy build args (`HTTP_PROXY`, `HTTPS_PROXY`, `FTP_PROXY`, `NO_PROXY`, both
cases) count as declared in every stage and for `FROM`, as both builders take them (`builtinAllowedBuildArgs`), so a
client's `FTP_PROXY=localhost/foreign` is checked as the image it names; client values are still forwarded, not
dropped (a deploy build behind a proxy needs them). A bare `ARG X` takes the global value when the global has
one, otherwise keeps what the stage had. buildah's inheritance is modelled as imagebuilder does it: the ARG lines
of the base stage are replayed as text at the start of the stage (a replayed `X=$Y` stays literal, which the gate
refuses as unreadable). A reference that either reading cannot resolve is refused; the 22 Nov code fell back to
the buildkit reading when buildah's failed, against this log's "a reference the gate cannot resolve is refused".
The 22 Nov comment that the old `rewrite_build` let the gate check build args podman never got was wrong: the
image check reads the rewritten query, so that fix was functional (#13).

**Mounts and grantcheck (#5, #10, #12, and a gap behind nit #15).**
- A read-only repo's config is read whenever its git dir was not covered by the writable pass. `g in git_dirs`
  alone skipped it when a worktree or `--separate-git-dir` checkout in the writable root put that git dir in the
  set, so a hooks path it named in the root went uncovered; git ran a hook planted there (#5).
- An unreadable `.git` file is a blocking grantcheck finding of its own (`gitfile:<path>`; in a read-only grant
  too, when a writable grant exists, as for an unreadable config), and the walk goes on, so the other repos'
  escapes are still checked; it used to turn the whole grant's check into a warning. A `.git` file is read as
  bytes and decoded as file names are: a non-UTF-8 one crashed the plan and the scan (#12). The read-only half of
  the symlinked-config test is added (#10, test only: it already refused).
- The 22 Nov entry above says a relative `core.hooksPath` resolves "against the checkout the git dir belongs to
  (..., linked worktree)". That overclaimed: the common config was read only for the main checkout, and git in a
  linked worktree resolves the same relative path against that worktree (checked with git: `.husky` ran
  `<worktree>/.husky/pre-commit`). Each linked worktree's git dir now reads the common config against its own
  work tree, so `<worktree>/.husky` is covered (or created empty and covered) like the main one.

**Scan (#6, #9, #16).** The start refs are checked with one `git cat-file --batch-check` (one `cat-file -e` per
ref took 17.9 s for 2,000 tags); a failing batch is reported like a failing `rev-list`. A failing `git log` has a
test (#9). The agent-state report covers Claude's `commands/`, `agents/` and `rules/` and Pi/OMP's
`agent/web-search.json`; the last by name and hash only, since it can hold search provider keys (#16).

**Registry, keys, session, selftest.** The lock tests now let the holder save a change before it releases and
check both edits survive, for `add`, `set`, `rm`, both `accept-*` and both deploy writers; dropping the decorator
or loading before the lock fails them (#11). A failed registry save removes its temporary (each has a unique name,
so nothing else would). `ab keys set` checks name clashes on the file names only, so a broken key file, the one
being replaced included, no longer refuses it before it asks; sessions and `ab keys ls` still refuse a broken one.
A signal during `prepare` ends the session with exit reason `signal` (Toulmin got `error`). The selftest's backup
check takes the snapshot path `backup.snapshot` returned to the session instead of re-deriving it from names with a
local-time floor, which failed across a DST change. The signal tests compare against the handler they found, not
`SIG_DFL` (they failed under `nohup`).

**Docs and help (#14, #15).** RUNTIME.md's upgrade steps rebuild and live-test Pi too; INSTALL.md's image table
and the live-test lists in INSTALL.md and README.md name Pi; progress.md lists the host checks the 22 Nov tree and
these fixes still need. `ab project init --help` (and USAGE.md, regenerated) no longer offers `--reviews`, which
init refuses; it still parses it, so the refusal names `ab project add`. design.md's first-deploy review text says
what the review shows (every key file in full, the rest by name).

## 30 Nov 2026: /dev/shm is a small writable tmpfs (review 30 Nov, launcher #9)

- **What:** every container built from `hardening.fixed_flags` (sessions, `ab profile install`, the deploy runner)
  gets `--tmpfs=/dev/shm:rw,nosuid,nodev,noexec,size=64m,notmpcopyup` (`hardening.SHM_TMPFS`). The audit accepts a
  tmpfs on `/dev/shm` only in exactly that spec, and no other tmpfs under `/dev`.
- **Why:** `--read-only` with `--read-only-tmpfs=false` leaves podman's own `/dev/shm` mounted read-only. Checked
  inside a session on 30 Nov: `shm on /dev/shm type tmpfs (ro,...,size=64000k)`, and `multiprocessing.Lock()` failed
  with `OSError: [Errno 30] Read-only file system`, so Python's Lock, Queue, Pool and ProcessPoolExecutor broke in
  every session. A writable shm adds no reach outside the container: it is private to the container's IPC
  namespace (`--ipc` stays forbidden), capped at podman's default size, and noexec/nosuid/nodev, so nothing on it
  runs. Counted against the container's memory limit like `/tmp`.
- **Unverified on host:** that podman 5.7.0 lets the user tmpfs replace its own `/dev/shm` under `--read-only`.
  Check: `make itest` (`tests.integration.test_step1_core`, `test_dev_shm_is_a_small_writable_noexec_tmpfs`).

## 30 Nov 2026: the launcher runs a pinned interpreter with the current directory off sys.path (review 30 Nov, #3)

- **What:** `make install` writes `exec env PYTHONPATH=<checkout> <the interpreter it ran under> -P -s -m agentbox`
  (absolute path; refuses below Python 3.11). An inherited `PYTHONPATH` is no longer appended. It also warns when
  the checkout is inside a registered project's grant (root or `data_rw`).
- **Why:** `python3 -m` puts the current directory first on `sys.path`, and `ab` is run from inside grants agents
  write: a `json.py`, `types.py` or `queue.py` an agent left in a project root ran on the host, as the user, at the
  next `ab` (checked 30 Nov: a planted `json.py` ran under the old launcher). `-P` drops that entry, `-s` the user
  site dir; an inherited `PYTHONPATH` with an empty entry would have put the current directory back. The warning
  covers the other half: a checkout inside a grant means a session's uncommitted launcher edits run on the host.
- **Re-run `make install`** after this (and after changing the Python the launcher should use).

## 30 Nov 2026: Claude's settings.json is reset when the profile does not supply it; profile files are read, never cleaned (review 30 Nov, #7, #8)

- **#7:** with `--no-profile` (or `profile = "off"`, or a profile without `settings.json`) the state's
  `settings.json` was left as the last session wrote it, `hooks`, `enabledPlugins` and `extraKnownMarketplaces`
  included, so a run meant to be bare ran what an earlier session planted. It is now reset to `{}` at start; the
  launcher's own keys (`skipDangerousModePermissionPrompt`, the plugin keys) are written after, as before.
- **#8 (from the 23 Nov review):** the state cleanup that removes a link or directory a session left at a state
  path (`_unlink_if_link`, now `_drop_non_regular`) was also applied, through `_read_text`, to the host profile's
  `CLAUDE.md`, so a `CLAUDE.md` directory in the live profile was deleted at session start. Profile files are read
  with `_read_profile_text`, which never changes anything and ignores a link or non-file.

## 30 Nov 2026: every profile load path is covered; agent-dir prompt files are moved aside (review 30 Nov, #4, #5, #6, #13)

- **#4, empty covers.** The profile snapshot holds files only, so a load directory the profile lacked, or had
  empty, got no mount, and the agent loaded that path from its writable per-project state (Claude `agents/`,
  `commands/`; OMP `rules/`, `prompts/`, `agents/`, `commands/`; Pi `prompts/`). With the profile on, every load
  directory an adapter declares in `profile_mounts` is now mounted read-only: the profile's, or the empty
  `<data>/profiles/<agent>/.empty` (`profile.empty_cover`; outside every snapshot, so the hash still means "what
  sessions get"). Also with no profile at all. With the profile off nothing is mounted, as before.
- **#5.** Claude: `rules/` (Claude Code 2.1.318 loads `$CLAUDE_CONFIG_DIR/rules/**/*.md` as user memory) is a
  profile load path, and `commands/` and `rules/` join the state paths migrated to the inbox. Pi: `agents/`
  (pi-essentials' subagent tool loads `~/.pi/agent/agents`, with write tools) is a profile load path. OMP:
  `SYSTEM.md`, `SYSTEM_TEMPLATE.md`, `RULES.md`, `APPEND_SYSTEM.md`, `PERSONALITY.md`, `WATCHDOG.md` and
  `TITLE_SYSTEM.md` in the agent dir are moved to the inbox at every start, as Pi's are (an empty read-only file
  would itself be the prompt). Moved items get a provenance record (#14).
- **#6.** pi-web-search 1.7.0 reads `PI_WEB_SEARCH_CONFIG` or `<agent dir>/web-search.json` and sends searches to
  the model named there; Pi sessions set the variable to `/nonexistent/agentbox/web-search.json` (ENOENT, which it
  treats as "use the current model"; the root is read-only, so it cannot be created). OMP does not load
  pi-web-search, so it is not set there. pi-context-prune 2.2.0 reads `<agent dir>/context-prune/settings.json`,
  which its `/pruner` command writes with the user's choices: moving it aside every start would wipe them, so a
  `summarizerModel` other than `default` is **reported at start** (Pi and OMP) instead. It can only name a model in
  the session's own registry, i.e. a provider with a key here.
- **#13.** pi-rules 0.1.1 loads `<cwd>/.claude/rules` with no trust check; Pi sessions cover it as `.pi` is
  (`REPO_CODE`). The Pi settings seed may no longer set `externalEditor`, or `skills`/`prompts`/`themes` entries
  that are relative or inside `~/.pi/agent` (Pi resolves relative entries there, Guessing from its docs; refusing
  them is the safe reading).
- Unverified on host: `make itest`, `make pi-live`, `make omp-live`, `make claude-live` (a session starts with the
  covers; the agents still find their skills).
- **#15 (last item).** A missing `~/.config/agentbox/omp/models.yml` (OMP and Pi share it) was silent and the
  session had no providers but the local model server; it is said at start now.

## 30 Nov 2026: promote leaves a deployed profile alone; inbox review state lives on the host (review 30 Nov, #1, #2, #14, #15)

- **#1 (Tim's decision).** When the live profile has an `origin`, `ab profile promote` commits nothing and prints
  the steps instead: copy the item into a clone of the profile repository, `git add`, commit, push,
  `./build.sh deploy`, then `ab profile dismiss`. It exits 1. A commit in the deployed clone made the next
  deploy refuse it as diverged. `--resolve` points at the profile repository's `plugins.toml` the same way.
- **#2.** Promote stages and commits only the promoted path (`git add -- <dest>`, `git commit -- <dest>`); `add -A`
  had committed the user's other uncommitted profile edits under the item's provenance.
- **#14.** The inbox (and so every sidecar) is writable by sessions, so a sidecar is a claim. The host's record --
  provenance written at teardown, and the content id seen at review -- is a ledger beside the agent's state dir,
  `<data>/projects/<project>/inbox-<agent>.json`, which no session mounts. An item is reviewed only while its
  content still has the reviewed id; one rewritten after review is listed again. An item with no ledger entry is
  shown with its sidecar's claims marked "unverified", and is never reviewed. Teardown overwrites a sidecar a
  session wrote for a new item. Items moved to the inbox at start get a ledger record. Items dismissed before
  today show up once more (their review was recorded only in the sidecar).
- **#15.** Promote copies links as links and checks the copy again (the item can change between the check and
  the copy); harvest escapes non-printable characters in agent-written names and fields and shell-quotes the
  suggested command; a snapshot is named by the hash of what was copied, not of a separate earlier pass;
  `content_id` reads in chunks and counts link targets; a user Containerfile may not COPY/ADD from the build
  context (the whole profile), because the built layer is keyed on the harness and the Containerfile only and
  would never see an edit to a copied file (`COPY --from=`, heredocs and `ADD <url>` stay allowed).

## 30 Nov 2026: plugin installs record their resolved packages, check catalog sources, and run no Bun scripts (review 30 Nov, launcher #10, #11, #12)

**#10, transitive npm dependencies float.** The entry of 5 Nov said that with every `ref` a sha "the declaration
is the lock" and the install's lockfile is only a receipt. Wrong for what the declared packages pull in: npm (Pi)
and Bun (OMP) resolve dependencies at install time, so two installs of the same plugins.toml can hold different
transitive versions. Tim's decision for this round: no committed lockfile and no `--locked`; instead each install
records every installed package -- name, version, integrity -- in `install.json` (`resolved`, `LOCK_VERSION` 2),
read on the host from the lockfile the package manager left in the tree (Pi: `npm/package-lock.json` and each git
package's own; OMP: `bun.lock` at the tree root, parsed allowing its trailing commas), without following links and
capped at 64 MB. A lockfile that is there but unreadable fails the install and keeps the previous tree.
`resolved_changes` is the difference from the previous install's set: added, removed, and the same version with a
different integrity, which is listed first. The install prints it. At session start (where staleness is already
reported) a session repeats a non-empty change for 7 days after the install (`RESOLVED_CHANGE_DAYS`), long enough
for the next sessions to show it, short enough not to become a line nobody reads; a lockfile that predates the
record says so, with the command that writes one. Claude's tree runs no package manager and records nothing.
plugins.py's docstring is corrected. Not covered: an OMP `[[repo]]` checkout that Bun installs dependencies into
outside the tree root's `bun.lock`, if OMP does that (unknown; the probe of 5 Nov saw one `bun.lock`).

**#11, a catalog entry's `source`.** The sha pins the catalog clone, not what a plugin entry in it points at. A
`source` that is an object (`github`, `url`, `npm`, ...) is fetched by Claude Code or OMP at whatever it holds that
day. The install now refuses, before `omp plugin install` and in the Claude catalog check, a plugin whose `source`
is not a relative path that resolves inside the clone (symlinks and `metadata.pluginRoot` applied), unless it is an
object source with a 40-hex `sha`. OMP reads `.omp-plugin/marketplace.json` first, then the Claude one; the catalog
name is checked for Claude only, as before.

**#12, Bun's defaults (unverified on host).** `omp plugin install` runs `bun install` in the tree, and Bun runs the
lifecycle scripts of its built-in "trusted" list and installs peers at their newest. The OMP script now writes the
tree's `package.json` (`{"name": "omp-plugins", "private": true, "trustedDependencies": []}`; OMP adds its
`dependencies` to it) and a `bunfig.toml` with `[install] peer = false` before the first OMP command. Whether OMP's
install keeps both is not checked here (no bun or OMP in a session): `ab profile install omp` on the host, then
`omp plugin list` in a session, is the check, and `cat ~/.config/agentbox/omp/plugins/package.json` after it should
still show `trustedDependencies: []` (if OMP rewrites the file without it, the setting is lost silently).

## 9 Dec 2026: the gate reads one ENV or ARG line as one step, and buildah's FROM build args

- **What:** in `gate_dockerfile.dockerfile_images`, all values of one `ENV` line are expanded against the state
  before the line (both builders); for `ARG` lines with several assignments, buildkit's reading applies them in
  order and buildah's expands every word against the state before the line, globals included, and an image
  either reading names is checked. ENV words are split with the file's `# escape=` character; a stage ARG's
  default sees the proxy build args (as ENV values and references already did); and for `FROM`, buildah's
  reading takes a client build arg once any line of the file declares that name with a bare `ARG NAME`
  (imagebuilder's GlobalAllowedArgs; a name no line declares still does not count).
- **Why:** the 9 Dec review found five Containerfiles the gate refused at 701065e and approved after the 22-30 Nov
  scoping work, each by checking `alpine` while the builder used `localhost/foreign` (another project's image).
  Builder semantics are from the Dockerfile reference and imagebuilder v1.2.19 as read before, not re-run here;
  tests/unit/test_gate_dockerfile_scoping.py pins each case.

## 9 Dec 2026: the inbox ledger is locked, and never overwritten when damaged

- **What:** ledger writes take an flock on `inbox-<agent>.json.lock`; an unparsable ledger makes a write raise
  instead of being replaced (a warning at teardown; at an OMP/Pi start it refuses the start with a repair message).
- **Why:** the ledger is the host's only record of reviews, and dismiss and teardown could race on it.
- **Rejected:** reading damage as an empty ledger (silently loses every record); keeping a backup copy (more state
  for a rare case).

## 9 Dec 2026: sidecar claims are six string keys, and stay unverified after review

- **What:** only `project, agent, session, preset, egress, added` are read from a sidecar, and only from a regular
  file; a ledger record made from claims keeps `unverified: true`, and teardown replaces it.
- **Why:** a symlinked sidecar copied a host file into the inbox, and one review turned forged provenance into
  "host-recorded" (9 Dec review).
- **Rejected:** dropping sidecar claims entirely (harvest would lose useful hints).

## 9 Dec 2026: promote refuses `.git`; the profile's git runs with core.fsmonitor off

- **What:** an inbox item holding a `.git` directory or file is refused by promote; copies skip `.git`; every git
  call on the profile passes `-c core.fsmonitor=false`.
- **Why:** an embedded repository's config ran a session-chosen command on the host at every `git status`.
- **Rejected:** stripping `.git` silently while copying (the user would not see what was dropped).

## 9 Dec 2026: user image layers build from an empty context

- **What:** `ab image build` passes the checked recipe through `-f` with an empty context directory.
- **Why:** `RUN --mount=type=bind` read profile files the layer key does not cover, so an edited file left a stale
  layer.
- **Rejected:** adding the profile hash to the key (every skill edit would force a rebuild, against the 4 Nov
  decision).

## 9 Dec 2026: only git object sources pass the catalog check

- **What:** an object `source` passes only as `github`, `url` or `git-subdir` with a 40-hex sha.
- **Why:** an npm source ignores `sha`, so a decoy sha passed the pin check.
- **Rejected:** refusing all object sources (the existing GitHub-sha form would break).

## 9 Dec 2026: the resolved record holds installed packages only

- **What:** npm `dev` entries, and optional (npm) or os/cpu-limited (Bun) entries absent from the tree, are left
  out of `install.json`.
- **Why:** dev-only bumps and other-platform builds were reported as changes.
- **Rejected:** matching os/cpu against the container's platform (the architecture is not known on the host side).

## 9 Dec 2026: Pi seed resource paths may not hold the agent dir

- **What:** a seed `skills`/`prompts`/`themes` entry that is the agent dir, inside it, or an ancestor of it is
  refused.
- **Why:** Pi discovers skills recursively (agentbox-profile-pi reference/pi/skills.md), so `~/.pi` would load the
  writable agent dir and the inbox.

## 9 Dec 2026: the personal-layer keep window counts from supersession

- **What:** `gc_user_layers` records when each layer is first seen superseded (`<data>/superseded-layers.json`)
  and removes it `image_keep_days` after that; if the record cannot be written, nothing is removed.
- **Why:** counting from the build deleted an old layer at the first sweep after a rebuild, breaking the
  `podman tag` rollback window design.md promises.
- **Rejected:** keeping build-time counting and changing the docs (gives up the rollback); estimating supersession
  from image or Containerfile times (a guess; the Containerfile mtime cannot be trusted).

## 9 Dec 2026: a mask path under a symlinked parent masks the real path in another grant

- **What:** replaces the 22 Nov "skipped with a note" (#27c): the mask goes on the real path when it lies in a
  session grant; nothing is created through the link; a target outside every grant is still skipped with a note.
- **Why:** the skip made a working mask disappear, with advice ("mask the real path") a root-relative mask
  cannot follow.
- **Rejected:** allowing `..` or absolute mask entries.

## 9 Dec 2026: `dev_images` reserved names stay a probe list

- **What:** the pi, base and per-agent `-user:latest` images join RESERVED_IMAGES; the test loops over
  `adapters.NAMES`.
- **Rejected:** refusing any pattern that starts with `localhost/agentbox-` (closer to design.md's wording, but a
  larger behaviour change than the fix needs). A pattern naming an exact user-layer tag key is still not caught.

## 9 Dec 2026: the deploy review escapes what it prints

- **What:** non-printable characters (except newline and tab in shown file text) and non-UTF-8 bytes print as
  `\xNN`; the returned path list stays raw so paths round-trip into git.
- **Why:** a committed file name could forge or erase lines in the review shown before a deploy.
- **Rejected:** git's own C-quoting (broke key-file matching).

## 14 Dec 2026: `--help` teaches a first session on its own; `--accept-grant-exposure`

- **What:** the help text was rewritten so a user who installed `ab` can work from `--help` alone; the README and
  docs/ are for depth. The top level defines project, grant and session, gives the first-run commands and says
  where files live. `keys` moved into the everyday list (a first run needs it); `profile` and `image` are
  "setup commands". `session start` says how a session ends (quitting the agent or closing the terminal: the
  launcher tears down when podman returns, so ctrl-p ctrl-q there ends it too), that `ab screen` is how to leave
  one running, and where clone-mode work lands. `project init` and `add` list only their own flags plus the
  data folders; every settings flag still parses there and is listed once, in `project set --help`. Presets are
  one per line, aliases folded (`build (pods)`), with shorter descriptions. The `--clear-<list>` flags no longer
  show (they still parse; `--unset <list>` empties a list). `--i-understand-grant-exposure` is now
  `--accept-grant-exposure`, matching `ab project accept-grant-exposure`; the old spelling still parses.
- **Why:** a naive review of the help alone (help text only, no README or code) could not finish detaching,
  getting clone-mode work out, or a first run, and found "grant" used about 15 times without a definition;
  `init`/`add`/`set` each printed the same ~140 lines.
- **Rejected:** a separate `ab project presets` command (the table is eight lines); dropping the old flag
  spelling (scripts and older notes use it).

## 15 Dec 2026: `deploy-check` accepts `security_opt: [no-new-privileges:true]`

- **What:** `deploy-check` refused any `security_opt`, but the deploy gate (and the dev tier) accept
  `no-new-privileges` and refuse every other option. The check now matches the gate: `no-new-privileges`,
  `no-new-privileges:true` or `=true` pass; anything else, or a mix, fails. The session notes and design.md say
  the same.
- **Why:** `no-new-privileges` only removes privilege, and hardened compose files carry it as standard
  (`read_only`, `cap_drop: [ALL]`, `no-new-privileges`). The check told agents to delete a hardening the gate
  would have taken.
- **Rejected:** accepting every `security_opt` (seccomp/label/apparmor changes loosen the container).

## 15 Dec 2026: a short "containers in this session" block leads the dev-tier notes (Tim)

- **What:** sessions with the dev podman socket now open the podman notes with five lines: no `docker`
  (podman and podman-compose), published ports, host networking and `external:` networks refused, services at
  `http://<service>.dns.podman:<port>`, and "if a stack cannot start here, say so instead of changing the
  stack". Every session's secret-file line now says `.env.dev` shows as `.env` in every folder, the real `.env`
  is never visible, and a file created during the session takes effect only from the next one.
- **Why:** the container guidance moved to an on-demand skill (`building-a-pod`, agentbox-skills); the
  always-on notes keep only what the sandbox enforces, short enough to be read.
- **Deviation from the request ("every session"):** the container lines appear only in sessions that have
  the dev podman socket. A session without one already says "No podman or docker socket is available", and
  telling it to use podman-compose would send it looking for a socket it does not have. The `.env.dev` lines
  are in every session.

## 15 Dec 2026: the `pod` template follows the building-a-pod compose rules (Tim)

- **What:** `ab project init pod` now writes, in both `compose.yaml` and `compose.dev.yaml`, `read_only: true`,
  `tmpfs: [/tmp]`, `security_opt: [no-new-privileges:true]`, `cap_drop: [ALL]`, `mem_limit: 256m` and a
  health check on `/healthz` (in Python, since the slim image has no curl); the Containerfile pins
  `python:3.12.8-slim` and sets `PYTHONDONTWRITEBYTECODE`; `.env.dev` holds `dev-dummy-` values, and the unused
  `DATABASE_URL` (no database service in the template) became `APP_API_KEY`.
- **Why:** a new project should start from the rules its agent is told to follow (agentbox-skills,
  `building-a-pod`). The dev stack carries the same hardening so a read-only or capability failure shows in a
  session, not first at deploy.
- **Kept:** published ports stay in `compose.yaml`, not in a host-only override, because `ab deploy` reads one
  compose file; the session runs `compose.dev.yaml`, which has none. `restart` is not in the dev file: the dev
  tier drops it. No `USER 1000` yet: the `data` named volume is root-owned on first use, so the app could not
  write `/data` without a chown step that only a real podman run can verify.
- **Unverified:** a real `ab project init pod` + dev-stack run and `ab deploy` (`make itest`, on the host).

## 15 Dec 2026: `deploy-check` warns when a service built from the repo is not hardened (Tim)

- **What:** a service with `build:` that lacks `read_only: true`, `cap_drop: [ALL]`,
  `security_opt: [no-new-privileges:true]` or a memory limit (`mem_limit`, or `deploy.resources.limits.memory`)
  gets one WARN line naming what is missing. Services that only pull an image are not checked.
- **Why:** the building-a-pod skill asks for these on images the project builds; the check is where an agent
  learns it missed one.
- **Rejected:** a FAIL (the deploy would refuse): many images, the project's own included, break under
  `read_only` or with every capability dropped, and the gate's job is containment, not style. Checking
  third-party images: they are the ones most likely to break, and the project cannot change them.

## 15 Dec 2026: every template's `.env.dev` holds only `dev-dummy-` secrets; `DATA_DIR` left it (Tim)

- **What:** the python template's dummy secrets are now `dev-dummy-app-secret-key` and `dev-dummy-api-token`,
  like the pod template's. Its `DATA_DIR` (a path setting, not a secret) is no longer in `.env.dev`: the
  code's default `./dev/data` applies in a session, and the real `.env` keeps the live path. One unit test
  checks every template: each `.env.dev` value starts `dev-dummy-`, and every `.env.dev` name is in `.env`.
- **Changes:** "6 Oct: the python template takes its data path from config" above. The path still comes from
  `DATA_DIR`; only the session's value moved from `.env.dev` to the code's default. `.env` and `.env.dev` no
  longer have the same keys: `.env.dev` ⊆ `.env` is what the deploy checks.
- **Rejected:** a `dev-dummy-` path (`DATA_DIR=dev-dummy-...` is not a folder), and exempting settings from
  the rule (then the check needs a list of which names are settings, per template).

## 15 Dec 2026: the pod template's base image is `python:3.15.3-slim` (Tim)

- **What:** `FROM docker.io/library/python:3.15.3-slim` (was `3.12.8-slim`, a December 2024 patch).
- **Source:** `docker-library/official-images`, file `library/python`, commit `17fc1082de44` (11 Dec 2026):
  3.15 is the newest line and 3.15.3 its newest patch; `3.15.3-slim` is Debian trixie. Docker Hub itself is
  not reachable from a session (egress), and that file is what the official image is built from.
- **How to move it:** the same file, the newest line's newest `-slim` tag; the unit test names the version, so
  a bump changes both.

## 15 Dec 2026: an itest for `userns_mode: keep-id` through podman-compose in a session (Tim)

- **What:** `tests/integration/test_keepid.py` runs one compose service with `userns_mode: keep-id` in a
  dev-tier session and asserts it starts as a non-root user, reports `keep-id`, and is removed by `down`.
- **Why:** the claim that only host-type user namespace modes are refused (`gate.NS_REFUSED`: host, path,
  container, ns) came from reading the gate, not from a run; the building-a-pod skill relies on it.
- **Status:** written in a session with no podman socket, so not run yet. If it fails, the skill's section 5
  says keep-id is refused and this entry records what the gate log showed.

## 15 Dec 2026: the pod template's dev stack is the live stack without ports (Tim)

- **What:** `compose.dev.yaml` is now exactly `compose.yaml` without `ports:`, both rendered from one body in
  `initproj.py`. The scaffold ships `tests/test_compose_dev.py` (runs with `python3` or pytest; needs PyYAML,
  which the agent images have), which fails when the two files differ in anything else. The dev file no longer
  binds `./dev/data` or names `.env.dev`: it uses the same `data` named volume (a session gets its own) and
  `env_file: .env`, which shows `.env.dev` in a session. The pod template drops `dev/data/`; `restart: always`
  is in both files now (the dev gate drops it). This changes the earlier entry today that kept `restart` out of
  the dev file.
- **Why:** two hand-kept files drift; the session would test a stack that is not the one deployed.
- **Chose a check over generating the file:** a generated compose.dev.yaml has to be regenerated by whoever
  edits compose.yaml, which needs a tool in the project or in agentbox, and a stale copy goes unnoticed until
  someone runs it. A test in the project's own suite fails where the agent already looks ("the project's own
  checks and tests pass"), and needs nothing from agentbox.
- **Rejected:** putting the check in `deploy-check`: other projects' dev files legitimately differ from their
  live ones, so the rule belongs to this template, not to the deploy contract.

## 15 Dec 2026: the pod template runs as UID 1000, with a `state` volume beside `data` (Tim)

- **What:** the template's Containerfile runs `RUN mkdir -p /data /state && chown 1000:1000 /data /state`
  as root, then `USER 1000`. Both compose files mount a second named volume, `state:/state`, for databases
  and app config (building-a-pod: databases on local storage; `/data` may be a network share elsewhere).
- **Why:** the building-a-pod app rules say run as UID 1000. A new, empty named volume should take the owner
  of the folder it is mounted over in the image (podman copies it up), so no chown step is needed at run time.
- **Unverified:** that copy-up holds on real podman, through the dev gate in a session, and through
  `ab deploy`. `tests/integration/test_pod_uid.py` checks all three on fresh volumes (`make itest`, on the
  host; this session has no podman). If a write fails there, the next step is Tim's call; no chown step is
  added without asking.

## 15 Dec 2026: the deploy notes say what the code does, and apply only to `ab deploy` projects (Tim)

- **What:** four corrections from a naive review of what a fresh agent is told. The deploy item now opens "If
  the project's own instructions say it is deployed another way, skip this item" (it is shown in every dev-tier
  session, and a project deployed by its own tooling read it as binding). A port with no address goes on the
  LAN address, and with no ports listed yet `deploy-check` only warns (both true in `deploycheck.py`, both
  read as failures). "The deploy sets ... the limits itself; a setting you write there is replaced" was wrong
  for `mem_limit`, which the gate keeps up to its maximum; now only restart, swap and the OOM score are named as
  replaced. The dev notes say restart policies are dropped, not refused.
- **Why:** each was a question or a wrong plan in the review.
- **Rejected:** hiding the deploy item for projects that never deployed: agentbox cannot tell a project that
  will use `ab deploy` from one that never will.

## 15 Dec 2026: the pod template's app has a login for pages and a key for the API (Tim)

- **What:** `app/main.py` in `ab project init pod` now serves browser pages only after a login: a form checks
  `APP_PASSWORD` (a secret of its own, never the API key) and sets a session cookie that is `HttpOnly`,
  `SameSite=Strict`, and `Secure` when a proxy in front says the request came over HTTPS
  (`X-Forwarded-Proto: https`). The cookie is a signed expiry time (HMAC-SHA256 under `APP_SECRET_KEY`), so the
  read-only container keeps no session store. Logging in and out, and every change, is a POST. `/api/`
  endpoints need `X-API-Key` (`APP_API_KEY`), compared in constant time; `/healthz` is open. Each secret is read
  from `NAME` or the file in `NAME_FILE`; the app exits naming a missing one. The scaffold's tests are stdlib
  `unittest` (`python3 -m unittest discover -s tests`), because the agent images have no pytest, and
  `tests/test_compose_dev.py` became a test case so the same command runs it.
- **Why:** pages a person opens cannot send an API-key header, and leaving them open would expose every page to
  any device on the network. Written once in the template so apps inherit it instead of each writing its own.
- **Rejected:** keys on the API only with open pages (Tim: not acceptable); a server-side session table (needs
  a writable store and a cleanup; a signed expiry needs neither, at the cost of no per-session logout: changing
  `APP_SECRET_KEY` logs everyone out).
- **Not built:** login rate limiting or lockout.

## 15 Dec 2026: an `ab project init job` template beside `pod` (Tim)

- **What:** a third template for a container that runs once and exits (building-a-pod, kind "job"): one
  `compose.yaml` service `job` with the all-containers hardening and UID 1000, and no restart policy, health
  check, published ports or `/healthz`; inputs in `/data/in` and outputs in `/data/out` of the `<n>_data` named
  volume; a skeleton that is safe to run twice (skips outputs that are already right, writes atomically),
  reports what it did on stdout and exits non-zero on failure; stdlib tests of exactly that. Registered with the
  `build` preset (the session needs podman). AGENTS.md says the scheduler starts it with `run --rm`, never
  `ab deploy`. AGENTS.md's container lines are now per template, so the python template is no longer told about
  a dev stack it does not have.
- **Why:** agentbox builds any kind of container; the pod template is a service, and a job built from it would
  carry a restart policy, a health check and ports it must not have.
- **No compose.dev.yaml:** with no ports the one file runs in a session as it is.
- **Not done:** `ab deploy` does not refuse a job project; it would start the job with `restart: always`. The
  template and the skill say not to; a refusal would need the deploy to know a service from a job.

## 15 Dec 2026: two session-note phrases a reviewer misread (Tim)

- **What:** "Where a directory has `.env.dev`, that file appears at `.env`, in every folder" now reads "In each
  folder that has a `.env.dev`, that file appears as `.env`" (it is per folder, not copied everywhere).
  `deploy-check` "reads the working tree; commit what it relies on" now says it needs no commit, and that
  `ab deploy` uses only what is committed.
- **Why:** the second naive-review round read the first as ambiguous and asked whether to commit before running
  the check.

## 15 Dec 2026: the templates answer what the second naive review asked (Tim)

- **What:** AGENTS.md gives the kinds "as made" and says to add any a change brings, and defers to the session
  notes on egress instead of naming an allowlist. Every README has a "Kinds, ports, settings and secrets"
  section. The pod app reads `STATE_DIR` (/state) and `DATA_DIR` (/data) as settings, so tests can use a
  temporary folder. The job template has a host-only `compose.host.yaml` binding host folders over `/data/in`
  and `/data/out` (Tim: agreed), and every place names the same scheduler command with a fixed project name,
  `podman-compose -p <name> -f compose.yaml -f compose.host.yaml run --rm job`; its AGENTS.md lists the pull,
  build, run and output-reading steps for a session; its example secret says to delete it when unused.
- **Why:** each was a question or a wrong guess in the second review round (a job's inputs could not be
  dropped into a named volume; `-p <name>-dev` and the README's volume name disagreed).
- **Unverified:** the host override on a real host (`make itest` does not run a scheduled job).
