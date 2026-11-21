# Whole-repo review at 701065e, 21 Nov: verified findings

**What this is.** A second pass over `2026-11-21-whole.md`. Each confirmed finding (1-29) and each nit was checked
again: reproduced against HEAD 701065e, where possible on fixtures under `/tmp` and in mutated copies of the repo
(the repo itself was not changed). It was then checked against the intent in `design.md` and `decisions.md`:
- a behaviour recorded as deliberate or accepted is not a bug;
- a fix that would break a documented goal is dropped.

Severities are this pass's, set against the threat model (mistake containment and cross-project isolation, not a
wall against a deliberately malicious agent). In the Trigger column:
- **ordinary**: ordinary use or an ordinary repo layout triggers it;
- **needs-malice**: only a deliberate agent triggers it. It stays listed when the code fails to do what a stated
  control says it does.

The original's "Possible issues (< 80)" table was not re-examined; most rows need real podman or buildah to settle.

## Dropped or corrected

- **#3 dropped: not a bug.** The build check reads the query that `rewrite_build` produced, not the client's.
  `gate.py:1418` returns the rewritten target, and `gate.py:1590` checks it. The rewrite drops every case
  variant of `buildargs` (`gate_images.py:21,289`) and appends exactly one. With the review's
  `buildargs`/`BuildArgs` pair, the check sees the same `localhost/foreign` that podman gets.
- **#25 narrowed to OMP.** The Claude package has no `dependencies`, only exact-pinned optional ones, so nothing
  floats. Its one script is the vendor's own `postinstall` (`node install.cjs`), which probably places the native
  binary, so `--ignore-scripts` would likely break the Claude image. OMP's dependencies use caret ranges and do
  float.
- **#29 corrected.**
  - `progress.md:20` has no restart text, and `RUNTIME.md` has no mask list: both citations were wrong.
  - On restart, the code is right: `decisions.md:3322-3330` makes `always` the intended policy ("The proposal's
    `unless-stopped` was my error"). The fix is to `progress.md:25`, not the code.
  - The scan-walk claim is partly true. See W1 below.
- **#14 list corrected.** A pod's NetworkMode check *is* tested. Rootfs and Sysctls are untested and were not
  listed.
- **#21:** `init --reviews` is not a documented feature (`design.md:261` and `decisions.md:2656` name only
  `ab project add`), and it fails safe. It is a nit: refuse the flag on `init`.
- **Registry-detection nit:** 3 copies can be merged, not 4. `deploycheck.py:61` must stay a copy, because the file
  is copied alone into sessions and is standard-library only (`session.py:440`).

## Findings

| # | Sev | Location | Problem | Evidence (this pass) | Trigger / intent | Fix |
|---|---|---|---|---|---|---|
| 1 | Medium | `gate_dockerfile.py:85-88` | A comment **or blank line** inside a line continuation ends the instruction early; buildkit skips such lines. | `FROM alpine` / `COPY \` / `  # from builder` / `  --from=localhost/foreign /a /b` gives only `alpine`. The same happens with a blank line, and with `RUN --mount=...,from=` after a comment. | ordinary file shape; nothing accepts it | Skip comment and blank lines while `cur` is open. |
| 2 | Medium | `gate_dockerfile.py:106-110` | The first `ARG` default wins, and stage-local ARGs feed later `FROM`s. Buildkit takes the last global ARG and scopes stage ARGs. | `ARG IMG=alpine` / `ARG IMG=localhost/foreign` / `FROM $IMG` gives `alpine`. The buildkit side is from its documentation, not run. | needs-malice. Contradicts `decisions.md:460` ("ARG defaults ... are substituted. A reference the gate cannot resolve is refused") | Keep the last value; keep global ARGs apart from stage ARGs. |
| 8 | Medium | `scan.py:446-451` | `_new_commits` ignores git's return code. | A start ref pruned mid-session (`reflog expire` + `gc --prune=now`) gives `(0, [], set())`. The same scan without the pruned ref finds the planted AWS key. | **ordinary**: rewriting history to remove a secret, then gc | Check `returncode`; drop missing start refs with `cat-file -e` first. |
| 9 | Medium | `deploy.py:131,146-148` | The deploy review's `git diff` lacks `--text`. | `.gitattributes` with `compose.yaml -diff` makes the review print `Binary files ... differ`. The only hint is `A .gitattributes` in the file list. | ordinary (`*.lock -diff` is common). Against `design.md:399`: git runs with no textconv from the repo's config "(it is agent-written)" | `--text`; show `.gitattributes` changes in full. |
| 13 | Medium | `session.py:804`, `deployrun.py:129,337` | Nothing tests that the session and deploy argv pass through `hardening.audit`. | With all 3 calls made no-ops, 290 related tests pass. | test gap on the backstop the design relies on | Patch-and-assert, as `test_installer.py:194` does. |
| 14 | Medium | `gate.py:491-589` | 12 post-create checks have no test. | Each mutation alone survives every gate test module: Cgroups disabled, OomKillDisable, OCIRuntime, ConmonPidFile, log path, HealthLogDestination, HealthcheckOnFailureAction, Secrets, VolumesFrom, swap, Rootfs, Sysctls. | test gap | One stored-doc mutation per check. |
| 15 | Medium | `README.md:3,29-30` | The README says `ab deploy` and Pi are not built, that exec is planned, and names only Claude and OMP. | `progress.md:25-26`, `design.md:640` and `adapters/__init__.py:101` say otherwise. | ordinary; the first file a user reads | Match progress.md. |
| 4 | Low-Medium | `mounts.py:420-422` | A relative `core.hooksPath` is resolved against the git dir instead of the work tree when the git dir is not named `.git`. | Separate git dir, and husky in a submodule: `<gitdir>/.husky` is covered, and real git ran `<worktree>/.husky/pre-commit`. `grantcheck.scan` returns `[]`. | ordinary layout opens the gap; harm needs a planted hook. Breaks the hooksPath cover in `design.md:205` | Resolve against the work tree (or cover both). |
| 7 | Low-Medium | `mounts.py:520-549` | A `data_ro` grant inside the read-write root is walked as read-write. | `ref/.env.dev` gives a rw `.env` bind and `create_files=['.../ref/.env']`, written on the host into the read-only grant. | ordinary but rare. A nested `data_ro` is allowed (`decisions.md:3591,3627`) | Pass nested ro grants as `skip_rel` to the root's walks. |
| 5 | Low | `mounts.py:433,475`; `grantcheck.py:56-78` | A symlinked `.git/config` gets no read-only cover, is not read, and is not a finding. | `.git/config -> ../cfg`: no config mount, and the scan returns `[]`. | the owner's layout plus malice | Make it a grantcheck finding, or cover its realpath. |
| 6 | Low | `grantcheck.py:206,225-238` | The escape check only looks at `<dir>/.git`. `git_overlays` skips bare repos and `.git/modules/*`, saying grantcheck reports them. | Bare `b.git` with hooksPath at the grant root: no finding, no cover. `_git_config_escapes` on that dir does report it. | needs-malice. Contradicts the `git_overlays` docstring | Run `_git_config_escapes` over `mounts.find_git_dirs()` (no extra walk). |
| 10 | Low | `toulmin.py:218-225` | A `must_not_mount` glob with a wildcard mid-path misses sources between its prefix and the match. | `violations(['/srv/*/keys'], ['/srv/a'])` gives `[]`. It is the only must_not_mount check (`session.py:467`). | latent: the contract's sample glob is trailing (`agentbox_toulmin_integration.md:66`), which is unaffected | Flag any source under the glob's literal prefix. |
| 11 | Low | `deploycheck.py:114-126` | The repo root is `""` in `tracked_dirs` but `"."` from `repo_path`. | `volumes: [".:/app:ro"]` gives `FAIL ... . is not committed`. | ordinary; fails safe (refuses a valid deploy) | Normalise `""`/`"."`. |
| 12 | Low | `deploycheck.py:304-306` vs `mounts.py:28` | The in-session `deploy-check` tries `compose.yaml` first; `ab deploy` tries `compose.yml` first. | Read both. `design.md:393` documents `compose.yaml` first, so `ab deploy` is the one off-spec. | ordinary when both files exist; the gate still enforces | One order (design.md's), pinned by a test. |
| 16 | Low | `hardening.py:39-66` | The audit checks that required flags are present, not that they win. | Accepted: `--read-only=false`, `--pids-limit=-1`, `--cap-drop=NONE`, `--user=root`, `--oom-kill-disable`, `--runtime=...`, `--cgroups=disabled`, `--memory-swap=-1`. Dropping `--memory-swap=` from the required list or `--systemd=` from the forbidden list survives the tests. | latent (no caller emits them). The docstring says no future code path can slip a flag in | Refuse a second value of a required flag; add the cases. |
| 17 | Low | `hardening.py:52-56` | The audit stops at the first argument without a dash. | `--label x --privileged img` is accepted. | latent: every caller writes `--flag=value` | Pass the image position explicitly. |
| 18 | Low | `registry.py:10`, `keys.py:17`, `gate_http.py:70` (used at :81, :92), `projectkeys.py:519,543` | A regex ending in `$`, used with `re.match`, accepts a trailing `\n`. | `ab project add $'foo\n'` writes TOML that breaks every later `ab project ls`. A gate header name `Foo\n` passes. | name: ordinary but rare. Header: needs-malice | `fullmatch`; `[0-9]` for `\d`. |
| 19 | Low | `gate_images.py:139` | Only the first 1 MiB of the Containerfile is parsed. | A `FROM localhost/foreign` after 1 MiB of padding is never checked. | needs-malice; fails open on the gate's own check | Refuse a larger file. |
| 20 | Low | `cli_project.py:292-315`, `registry.py:76-87` | Registry edits are read-modify-write with no lock and a shared `.tmp`. `ab deploy` writes the registry too (`deployrun.py:194-198,472-477`). | Read; a race loses an update or hits ENOENT. The quoting half only bites on a key `validate_entry` already refuses: a nit. | ordinary with two terminals | flock around load-save; a unique temp name. |
| 21 | Low | `cli_project.py:339-346` | The clone cleanup's `except` also wraps the steps after the registry save. | A failure (e.g. Ctrl-C) after `_add_registered` deletes a registered reviewer's root. `initproj.make` checks the registry first; `add` does not. | ordinary, in a narrow window | Check the registry before `rmtree`. |
| 22 | Low | `projectkeys.py` validators, `config.py:233-258`, `keys.py:49` | No type checks on hand-edited TOML, and key names that differ only by `-`/`_` share one env var. | `extra_domains=[1]` gives `AttributeError`. `env_name('my-llm') == env_name('my_llm')`. The review's `projectkeys.py:612-637` cite is wrong. | the owner's hand edits; fails safe | Type-check against defaults; refuse colliding names. |
| 23 | Low | `adapters/claude.py:48-53,313`; `profile.py:466` | Host start-up crashes on state-dir content a session can leave. | `{"projects": []}` gives `AttributeError`, and `{"projects": {"/x": []}}` gives `TypeError` (not in the original). A directory at `settings.json` gives `IsADirectoryError`. All print a traceback. | ordinary agent mistake; `test_claude_state.py:2` says the agent can write here; `reset-state` recovers | Reset non-dict values; rmtree or `AgentboxError`. |
| 24 | Low | `installer.py:646`; `installer.py:183-191`, `plugins.py:245-265` | `--resolve` uses a fixed name. The OMP script re-clones a shared marketplace for each plugin. | `job.name = f"{prefix}resolve-{agent}"` undoes d3ec7fc's per-run names (`installer.py:376`) for `--resolve`. `_check_unique` allows two `[[plugin]]` entries on one marketplace with different refs. The exit-97 and swapped-catalog outcomes were not run. | **regression of the 20 Nov fix**, ordinary | Random suffix; clone each marketplace once and refuse differing refs. |
| 25 | Low | `images/omp/Containerfile:70-72` | OMP is installed with `npm install -g` and no lockfile; its caret-range dependencies float per build and their install scripts run. | `npm view`: `@babel/parser ^7.29.7`, `@opentelemetry/* ^...`. Pi has `--ignore-scripts` (`decisions.md:3472`); OMP has no recorded reason. | build-time supply chain, no agent involved | `--ignore-scripts` if OMP runs without its scripts, or a shrinkwrap. |
| 26 | Low | `deploy.py:141-148`; `selftest/__init__.py:206` | `--name-status` is used without `-z`; the selftest's backup check is a substring match. | `caf\303\251/compose.yaml` comes out quoted, so no diff is shown for it. Snapshot names `<stamp>-<session>` and reused session names mean an old `-proj10` passes for `-proj1`. | ordinary | `-z`; check the exact snapshot path. |
| 27a | Low | `scan.py:456` | `splitlines` also splits on `\f`, `\v`, `\x1c-\x1e`, `\x85` and `\u2028/9`. | `x = 1 \f AKIA...` is missed by the commit scan. | needs-malice in practice | `split("\n")`. |
| 27b | Low | `miniyaml.py:156` | An empty `-` item misparses. | `a:\n-\n- b` gives `{'a': [['b']]}`; YAML gives `[None, 'b']`. | ordinary but rare; silent | Treat an empty `-` as null. |
| 27c | Low | `mounts.py:252,676` | A mask's `makedirs` follows a symlinked parent out of the grant (the inside check is lexical). | `link -> ../outside`, `mask=['link/sub']` creates `outside/sub`. | the owner's layout; an empty dir | Check the realpath. |
| 27d | Low | `session.py:278-308`, handlers at `:876-901` | No SIGTERM/SIGHUP handler during `prepare`. | Read: SIGINT is handled; a closed terminal during the history read or backup skips teardown. gc reaps the containers (`liveness.py:217-247`). Not run: whether the Toulmin session is left behind. | ordinary | Install the handlers before `prepare`. |
| 28 | Low | `test_egress.py:67-72`; `test_review_step5.py:1798`; `gate_images.py:262`; `gate.py:875` | Test gaps. | The egress test misses 6 of 16 ranges (`192.0.0.0/24`, `198.18.0.0/15`, `224.0.0.0/4`, `240.0.0.0/4`, `::/128`, `ff00::/8`). A `MAX_CONNECTIONS` change survives, as do the `type=env` refusal reduced to `k == "env"` and the label order flipped. | test gaps | Assert the full list and the default wiring; add the cases. |
| 29 | Low | `progress.md:25`; `cli.py:76`; `INSTALL.md:12`; `RUNTIME.md:38-51`; `design.md:648-673`; `session.py:1177` + `deployrun.py:320` | Stale docs, and duplicated limits. | `progress.md:25` says `unless-stopped`, but `always` is intended. Pi is missing from `cli.py:76`, from `INSTALL.md:12`, and as a row in RUNTIME's executables table. The design.md command table lacks `project sync`, `profile install`, `image build`, `screen`, and `deploy --down`. The limits `1<<30 / 1024 / 4<<30 / 4096` are literal in two places (rule: `decisions.md:407`). | docs only | Update the docs; one constant for the limits. |
| W1 | Low | `scan.py:251,475` vs `design.md:197` | The start-of-session snapshot walks each grant twice (`worktrees()`, `files_state()`), outside `mounts.Tree`; the end report does too. design.md says one scandir per directory per start. | Read. `decisions.md:3822` drops the Tree on purpose ("so nothing later walks a stale snapshot"), so reusing it is **not** the fix. | performance and doc wording | Merge the two snapshot walks (mind their different venv skips), or narrow design.md:197. |

## Nits (verified)

- `cli.py:72,78`: the epilog says "the advanced commands below", but the block prints above it.
- `cli_keys.py:38`: `ab keys rotate` offers `omp` and `pi`, but `:30` refuses them. Only `rotate claude` is
  supported (`design.md:293,675`), and `tokens.py:16` points users at `ab keys rotate <agent>`.
- `Makefile:233`: the version-label check passes on an empty label. It is latent, because each Containerfile
  defaults its version ARG.
- `--data-env` help hand-types the env-file list. It matches `mounts.ENV_FILES` today, but nothing pins it.
- Registry detection is copied 3 times that could be merged (`gate_images.py:221`, `gate_dockerfile.py:14,232`).
- `read_chunked` does not check the CRLF after a chunk, and accepts `1_0`, `+3`, `0x3` and ` 3 `. No desync
  was found, because the gate re-frames the body with its own Content-Length (`gate.py:1548,1554`).
- `registry.dump` writes keys unquoted. It bites only on a key that validation already refuses.
- `init --reviews` always fails (safely). Refuse the flag on `init`.

## Coverage of this pass

- **Reproduced** (Python against HEAD, fixtures in `/tmp`): 1, 2, 4-11, 16-19, 21-23, 26, 27a-c, and the nits.
- **Mutation runs on a `/tmp` copy:** 13, 14, 16, and 28. Those used the related test modules only, not the full
  suite.
- **Read only:**
  - 12, 20, 24 (marketplace half), 27d, 29, W1;
  - the buildkit side of #2 (from its documentation);
  - the npm metadata behind #25 (`npm view`).
- **Not run:** podman, buildah and omp; the full `make test`.
