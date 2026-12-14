# `ab` command reference

The full `--help` for every `agentbox` (`ab`) command and subcommand. This file is **generated** from the CLI, so it is exactly what the installed launcher prints. Regenerate it with:

```bash
python3 docs/gen_usage.py > docs/USAGE.md
```

For the two command namespaces and when to reach for each, see `docs/design.md` (Usage) and `docs/PERSONALIZATION.md`. In short: **`ab project`** manages the durable registry entries (configuration), **`ab session`** manages the live sandboxed runs, and `ab session start` / `ab project init` are the verbs that create them.

## Contents

- [Top level](#top-level)
- [ab project](#ab-project)
- [ab session](#ab-session)
- [ab screen](#ab-screen)
- [ab deploy](#ab-deploy)
- [ab profile](#ab-profile)
- [ab image](#ab-image)
- [ab keys](#ab-keys)

## Top level

### `ab`

The launcher. Two nouns: `ab project` is the saved configuration (init, add, set, ...), `ab session` is the live run (start, attach, kill, ...). `ab screen` is the tmux workspace.

```text
usage: ab [-h] <command> ...

agentbox: run coding agents (Claude Code, OMP, Pi) in rootless podman sandboxes.

positional arguments:
  <command>
    project   register and configure projects
    session   start, list and end agent runs
    screen    tmux workspaces: agent panes and host shells for a project
    keys      the Claude token and provider API keys
    deploy    run a project's live stack from a git commit (on the host, not
              in a session)

options:
  -h, --help  show this help message and exit

setup commands (optional; `--help` on each):
  profile                    your skills for every session, and the inbox sessions write to
  image                      your own image layer on top of an agent's image

terms:
  project  a saved setup: a code folder (its root) and a preset (network, podman, what is writable)
  grant    a host folder a session mounts: the root, and any --data-ro/--data-rw folders
  session  one live agent run in a project (one per project at a time)

first run (after docs/INSTALL.md):
  ab keys rotate claude                          store the token from `claude setup-token`
  ab project add web ~/repos/web --preset build  register a code folder
  ab session start claude web                    run the agent; the session ends when you quit
  ab screen start web                            or in tmux: Ctrl-b d leaves it running,
                                                 `ab screen attach web` returns

files: ~/.config/agentbox (settings, keys, profiles); ~/.local/share/agentbox (state, backups,
  clones, logs). Reference: docs/USAGE.md in the agentbox source.
```

## ab project

### `ab project`

Manage the durable registry entries — a project names a code grant, a preset and any extra data grants. One project has many sessions over time.

```text
usage: ab project [-h] <verb> ...

register and configure projects (a code folder and a preset; `ab --help` defines the terms)

positional arguments:
  <verb>
    init      create a new git repo from a template and register it
    add       register an existing code folder
    ls        list registered projects (name, preset, root)
    show      print every effective setting and whether it came from the
              preset or an override
    set       change a project's settings (not while its session runs)
    rm        unregister projects (files, agent state and backups stay; see
              purge, clean)
    sync      reviewer projects: move the reviewer's clone to the builder's
              last commit and copy its reviews/*.md to the builder's .review/

options:
  -h, --help  show this help message and exit

checks, repairs and cleanup (`--help` on each):
  check                      show why a start is refused: secrets or live data the grant scan finds
  selftest                   check the sandbox holds for a project (network, mounts, podman) in a
                             throwaway session
  accept-grant-exposure      last resort: let sessions start although a grant holds secrets or live
                             data (for what the scan finds now)
  accept-history-secrets     let sessions start although secret file names are in git history
                             (revoke those secrets first)
  reset-state                wipe a project's agent memory, settings and transcripts (asks; a copy
                             goes to its backups)
  purge                      delete a project's agent state, inbox and backups for good (lists them;
                             --yes deletes)
  clean                      delete the clones that clone-mode sessions left (fetch what you want
                             from them first)

refused at start? `ab project check <p>` says why.

examples:
  ab project add web ~/repos/web --preset build
  ab project set web --egress open
  ab project show web
  ab project ls
  ab project rm web
```

### `ab project init`

Scaffold a new project with a safe-by-construction layout (secrets masked, live data in a named volume) and register it, so a fresh project starts a session with no warnings.

```text
usage: ab project init [-h] [--upstream URL] [--preset PRESET] [--data-ro DIR]
                       [--data-rw DIR] [--reattach | --fresh]
                       {pod,python} name

create ~/repos/<name> (AB_REPOS_DIR) from a template, as a git repo that keeps secrets and live data out of the code, and register it

positional arguments:
  {pod,python}     `pod`: a compose service, its data in a named volume;
                   `python`: a script or library that reads its data folder
                   from DATA_DIR
  name             project name (also the folder name)

options:
  -h, --help       show this help message and exit
  --upstream URL   git remote to push the first commit to (code only, not .env
                   or data)
  --preset PRESET  security preset (the list is below)
  --data-ro DIR    also mount this folder read-only (input data outside the
                   root; repeatable)
  --data-rw DIR    also mount this folder read-write (output data outside the
                   root; repeatable)
  --reattach       only when the name has old agent state from another folder:
                   keep it
  --fresh          only when the name has old agent state: archive it to
                   backups and start empty

presets (default: the template's; pod: build, python: script):
  lockdown          review only: model API only, no podman, approvals on
  build (pods)      build, run and test the project's own dev stack (package registries)
  build-open        like build, plus the open web
  script (python)   scripts and data processing, no podman (package registries)
  research          review, plan and research on the open web; no podman; root writable
  planner           read and plan, never edit: root read-only, plans go to a --data-rw folder; no podman
  operate           inspect the deployed stack (observe tier); data read-only
  analysis-offline  sensitive data: model API only, no podman, data read-only

Any `ab project set` flag works here too (see `ab project set --help`).
Then: ab session start claude <name>

examples:
  ab project init pod filelab
  ab project init python dataproc --upstream git@github.com:me/dataproc.git
```

### `ab project add`

Register a project with a preset, validating it against overlap and grant exposure.

```text
usage: ab project add [-h] --preset PRESET [--data-ro DIR] [--data-rw DIR]
                      [--reviews BUILDER] [--reattach | --fresh]
                      name [root]

register an existing code folder

positional arguments:
  name               a short name for the project (lower-case letters, digits,
                     '-' or '_')
  root               the code folder (the root): it must not overlap another
                     project's. Not needed with --reviews

options:
  -h, --help         show this help message and exit
  --preset PRESET    security preset (the list is below)
  --data-ro DIR      also mount this folder read-only (input data outside the
                     root; repeatable)
  --data-rw DIR      also mount this folder read-write (output data outside
                     the root; repeatable)
  --reviews BUILDER  make this a reviewer of project BUILDER, in a clone of
                     its repo (made next to it when no root is given); `ab
                     project sync` updates it
  --reattach         only when the name has old agent state from another
                     folder: keep it
  --fresh            only when the name has old agent state: archive it to
                     backups and start empty

presets:
  lockdown          review only: model API only, no podman, approvals on
  build (pods)      build, run and test the project's own dev stack (package registries)
  build-open        like build, plus the open web
  script (python)   scripts and data processing, no podman (package registries)
  research          review, plan and research on the open web; no podman; root writable
  planner           read and plan, never edit: root read-only, plans go to a --data-rw folder; no podman
  operate           inspect the deployed stack (observe tier); data read-only
  analysis-offline  sensitive data: model API only, no podman, data read-only

Any `ab project set` flag works here too (see `ab project set --help`).
Then: ab session start claude <name>. Refused? `ab project check <name>` says why.

examples:
  ab project add web ~/repos/web --preset build
  ab project add dataproc ~/repos/dataproc --preset script --data-ro ~/data/raw --data-rw ~/data/out
  ab project add notes ~/repos/notes --preset research
  ab project add svc ~/repos/svc --preset build-open --podman dev
  ab project add web-review --reviews web --preset script   clone web to ~/repos/web-review
```

### `ab project ls`

List the registered projects.

```text
usage: ab project ls [-h]

list registered projects (name, preset, root)

options:
  -h, --help  show this help message and exit

examples:
  ab project ls
```

### `ab project show`

Print a project's effective settings and whether each came from the preset or an override.

```text
usage: ab project show [-h] name

print every effective setting and whether it came from the preset or an override

positional arguments:
  name        the registered project to inspect

options:
  -h, --help  show this help message and exit

examples:
  ab project show web
```

### `ab project set`

Change a registered project's settings in place, re-validated, with the same flags `ab project init`/`ab project add` take. Refused while a session for the project is live.

```text
usage: ab project set [-h] [--preset PRESET] [--data-ro DIR] [--data-rw DIR]
                      [--egress MODE] [--code ro|rw] [--extra-domain DOMAIN]
                      [--build-memory SIZE] [--base-branch BRANCH]
                      [--profile on|off] [--mask-skip DIR] [--mask PATH]
                      [--podman TIER] [--compose-project NAME]
                      [--dev-image PATTERN] [--swap TARGET=STANDIN]
                      [--toulmin | --no-toulmin] [--data-env on|off]
                      [--data-bind on|off] [--mount MODE] [--reviews BUILDER]
                      [--observe-logs | --no-observe-logs] [--lan-addr ADDR]
                      [--deploy-port PORT] [--deploy-bind DIR]
                      [--deploy-file PATH] [--deploy-compose PATH]
                      [--deploy-external NAME] [--accept-history-secrets]
                      [--accept-grant-exposure] [--unset KEY]
                      name

change a project's settings (not while its session runs). A flag you give overrides the preset;
a list flag replaces the stored list. `ab project show` prints the result. To move the root: rm, then add.

positional arguments:
  name                  the project to change

options:
  -h, --help            show this help message and exit
  --preset PRESET       security preset (the list is below)
  --data-ro DIR         also mount this folder read-only (input data outside
                        the root; repeatable)
  --data-rw DIR         also mount this folder read-write (output data outside
                        the root; repeatable)
  --egress MODE         network: `locked` (model API only), `packages` (+
                        package registries) or `open` (+ any public host); the
                        LAN is always refused
  --code ro|rw          mount the root read-only or read-write
  --extra-domain DOMAIN
                        allow one more domain through the network filter
                        (repeatable)
  --build-memory SIZE   memory limit for each build in the dev tier (default
                        2g)
  --base-branch BRANCH  the branch work lands on: the end-of-session scan
                        lists its new commits
  --profile on|off      load your profile, plugins and personal image in
                        sessions (default: on)
  --mask-skip DIR       a huge folder the secret-mask walk skips for speed;
                        still scanned (repeatable)
  --mask PATH           hide a file or folder from sessions (it reads empty);
                        a bare name (`data`) everywhere, `./data` that one
                        path. Left out of the backup (repeatable)
  --podman TIER         podman access: `none`, `observe` (read the deployed
                        stack) or `dev` (run the agent's own <project>-dev
                        stack)
  --compose-project NAME
                        the deployed stack's compose project, for observe
                        (default: the project name)
  --dev-image PATTERN   dev tier: also allow images matching this pattern,
                        e.g. localhost/myapp:* (repeatable)
  --swap TARGET=STANDIN
                        show STANDIN in place of the masked file TARGET, e.g.
                        .env.local=.env.dev (repeatable; the default is
                        .env=.env.dev)
  --toulmin, --no-toulmin
                        connect sessions to the Toulmin tool server (needs
                        `tm`; default: off)
  --data-env on|off     `on`: sessions see the REAL env files (`.env`,
                        `.env.*`, `*.env`) in the root, instead of the masks
                        and `.env.dev`; `.netrc`, `.pgpass`, `*.pem`, `*.key`,
                        `*.p12`, `*.pfx`, `*.jks`, `secrets/` stay masked.
                        WARNING: only for an agent you trust: the agent can
                        read/print/send these secrets; masks are the safety
                        net you are turning off. Default: off
  --data-bind on|off    `on`: the live data in `./data` is visible and
                        writable, and not backed up. WARNING: only for an
                        agent you trust: the agent can read/print/send these
                        secrets; masks are the safety net you are turning off.
                        Default: off
  --mount MODE          `checkout` (default): sessions edit your folder;
                        `clone`: each session works in its own clone, on
                        branch agentbox/<session>
  --reviews BUILDER     make this a reviewer of project BUILDER, in a clone of
                        its repo (made next to it when no root is given); `ab
                        project sync` updates it
  --observe-logs, --no-observe-logs
                        let observe read the deployed stack's logs (default:
                        off; logs can hold secrets)
  --lan-addr ADDR       `ab deploy`: this host's LAN address to publish on
  --deploy-port PORT    `ab deploy`: a port the stack may publish (repeatable)
  --deploy-bind DIR     `ab deploy`: a host folder the stack may bind, e.g. a
                        media library (repeatable)
  --deploy-file PATH    `ab deploy`: an untracked file copied in beside .env
                        (repeatable)
  --deploy-compose PATH
                        `ab deploy`: the compose file, when it is not at the
                        root
  --deploy-external NAME
                        `ab deploy`: an `external:` volume or network the
                        stack may use (repeatable)
  --accept-history-secrets
                        go ahead although secret file names (.env, *.key, ...)
                        are in git history
  --accept-grant-exposure
                        go ahead although a grant holds secrets or live data
                        (better: move them out or --mask them)
  --unset KEY           drop a setting so the preset's value applies again; a
                        list is emptied (repeatable). One of: compose, egress,
                        podman, caps, secrets, approvals, data, code, data_ro,
                        data_rw, extra_domains, compose_project, observe_logs,
                        dev_images, mask_skip, swap, mask, toulmin, data_env,
                        data_bind, mount, reviews, base_branch, build_memory,
                        profile, lan_addr, deploy_ports, deploy_binds,
                        deploy_files, deploy_compose, deploy_external,
                        deploy_adopted

presets:
  lockdown          review only: model API only, no podman, approvals on
  build (pods)      build, run and test the project's own dev stack (package registries)
  build-open        like build, plus the open web
  script (python)   scripts and data processing, no podman (package registries)
  research          review, plan and research on the open web; no podman; root writable
  planner           read and plan, never edit: root read-only, plans go to a --data-rw folder; no podman
  operate           inspect the deployed stack (observe tier); data read-only
  analysis-offline  sensitive data: model API only, no podman, data read-only

examples:
  ab project set web --egress open
  ab project set web --preset analysis-offline
  ab project set web --unset egress --unset extra_domains
```

### `ab project rm`

Remove projects from the registry; their files, state and backups are left untouched.

```text
usage: ab project rm [-h] name [name ...]

unregister projects (files, agent state and backups stay; see purge, clean)

positional arguments:
  name        project names (a bad name removes none)

options:
  -h, --help  show this help message and exit

examples:
  ab project rm web
  ab project rm web old-thing
```

### `ab project sync`

Bring a reviewer project's clone up to date with its builder (allowed while either is live).

```text
usage: ab project sync [-h] [--branch BRANCH] name

reviewer projects: move the reviewer's clone to the builder's last commit and copy its reviews/*.md to the builder's .review/

positional arguments:
  name             a reviewer project (`--reviews`), or a builder to sync all
                   its reviewers

options:
  -h, --help       show this help message and exit
  --branch BRANCH  the builder's branch to check out (default: the branch the
                   builder is on)

examples:
  ab project sync web-review                 fetch, check out web's branch detached, copy reviews
  ab project sync web                        every reviewer of web
  ab project sync web-review --branch feature-x
```

### `ab project check`

Read-only: run the grant scan a session runs, print the findings, and say whether they still match what was accepted. Exits 1 if a session would refuse.

```text
usage: ab project check [-h] name

show why a start is refused: secrets or live data the grant scan finds

positional arguments:
  name        the registered project to scan

options:
  -h, --help  show this help message and exit

To fix a finding: move it out of the folder, or `ab project set <p> --mask PATH`. Last resort:
`ab project accept-grant-exposure <p>`.

examples:
  ab project check web
```

### `ab project clean`

Remove a project's per-session clones (clone mode) that no live session uses.

```text
usage: ab project clean [-h] [--yes] name

delete the clones that clone-mode sessions left (fetch what you want from them first)

positional arguments:
  name        the project whose clones to remove

options:
  -h, --help  show this help message and exit
  --yes       remove them (without it: list what would go)

examples:
  ab project clean web
  ab project clean web --yes
```

### `ab project selftest`

Spin up a throwaway session and prove the sandbox boundaries hold (posture, egress, mounts, podman scoping).

```text
usage: ab project selftest [-h] [--json] {claude,omp,pi} name

check the sandbox holds for a project (network, mounts, podman) in a throwaway session

positional arguments:
  {claude,omp,pi}  agent to run the checks as
  name             the registered project to test

options:
  -h, --help       show this help message and exit
  --json           print results as JSON instead of a table

examples:
  ab project selftest claude web
  ab project selftest claude web --json
```

### `ab project accept-grant-exposure`

Record that you accept the secrets/live data grantcheck found in a project's grant.

```text
usage: ab project accept-grant-exposure [-h] name

last resort: let sessions start although a grant holds secrets or live data (for what the scan finds now)

positional arguments:
  name        the registered project to record the acknowledgement for

options:
  -h, --help  show this help message and exit

examples:
  ab project accept-grant-exposure web
```

### `ab project accept-history-secrets`

Record that you accept (after rotating) the masked file names in a project's git history.

```text
usage: ab project accept-history-secrets [-h] name

let sessions start although secret file names are in git history (revoke those secrets first)

positional arguments:
  name        the registered project to record the acknowledgement for

options:
  -h, --help  show this help message and exit

examples:
  ab project accept-history-secrets web
```

### `ab project reset-state`

Wipe a project's agent state (memory, settings, transcripts), keeping a copy.

```text
usage: ab project reset-state [-h] [--yes] name

wipe a project's agent memory, settings and transcripts (asks; a copy goes to its backups)

positional arguments:
  name        the registered project whose agent state to wipe

options:
  -h, --help  show this help message and exit
  --yes       do not ask for confirmation

examples:
  ab project reset-state web
  ab project reset-state web --yes
```

### `ab project purge`

```text
usage: ab project purge [-h] [--yes] name

delete a project's agent state, inbox and backups for good (lists them; --yes deletes)

positional arguments:
  name        the project whose agent state to delete (registered or not)

options:
  -h, --help  show this help message and exit
  --yes       go ahead and delete

examples:
  ab project purge web
  ab project purge web --yes
```

## ab session

### `ab session`

The live runs — start one, attach to it, list, preview, kill and garbage-collect.

```text
usage: ab session [-h] <verb> ...

agent runs, one per project. A session ends when its agent exits or its terminal closes; to leave one running, start it in `ab screen`. Verbs take a project or a session id.

positional arguments:
  <verb>
    start     run an agent on a project in this terminal
    attach    open another terminal on a running session (detach it with
              ctrl-p ctrl-q)
    ls        list sessions with their project, start time, age and idle time
    kill      end a session you cannot quit normally (your files stay; logs
              and the scan are kept)

options:
  -h, --help  show this help message and exit

less common (`--help` on each):
  preview                    serve a port of a service the session started (its dev stack) on
                             127.0.0.1; reach it with ssh -L
  gc                         remove what dead sessions left and images nothing uses (runs by itself
                             after a boot; backups, state and clones stay)

examples:
  ab session start claude web
  ab session attach web
  ab session ls
  ab session preview web web:8000
  ab session kill web
  ab session gc
```

### `ab session start`

Start an agent session against a project in the foreground — build the sandbox, run the agent, tear it down on exit.

```text
usage: ab session start [-h] [--shell] [--no-tty] [--no-profile]
                        [--timeout SECONDS]
                        {claude,omp,pi} project

run an agent on a project in this terminal. The session ends when you quit the agent or
close the terminal; to leave it running and come back later, use `ab screen start`.

positional arguments:
  {claude,omp,pi}    the agent to run
  project            the registered project to run against; anything after a
                     `--` is passed through to the agent or shell

options:
  -h, --help         show this help message and exit
  --shell            run a bash shell in the sandbox instead of the agent
  --no-tty           do not allocate a TTY (for non-interactive or piped runs)
  --no-profile       this run only: no profile, plugins or personal image (`ab
                     project set <p> --profile off` for good)
  --timeout SECONDS  time limit for a non-interactive run (default 3600;
                     ignored for interactive sessions)

the work: by default the agent edits your folder itself (review it with git). With
  `ab project set <p> --mount clone` it works on branch agentbox/<session> in its own clone,
  ~/.local/share/agentbox/projects/<p>/clones/<session>/; fetch that branch from there.
before: the grants are scanned (a refusal: `ab project check <p>`) and the root is backed up.
after: the sandbox is removed and what changed is scanned (anything notable is printed).

examples:
  ab session start claude web
  ab session start claude web --shell         a bash shell in the sandbox instead of the agent
  ab session start claude web -- --resume     pass everything after -- to the agent
```

### `ab session attach`

Re-attach a terminal to the session already running for a project (or a session id).

```text
usage: ab session attach [-h] project

open another terminal on a running session (detach it with ctrl-p ctrl-q)

positional arguments:
  project     the project whose running session to attach to (one per
              project), or the session id itself

options:
  -h, --help  show this help message and exit

examples:
  ab session attach web
  ab session attach ab-claude-web-1   by session id
```

### `ab session ls`

List sessions with their project, start time, age and idle time.

```text
usage: ab session ls [-h]

list sessions with their project, start time, age and idle time

options:
  -h, --help  show this help message and exit

examples:
  ab session ls
```

### `ab session kill`

Tear down a session and everything it created, keeping its logs and end-of-session scan.

```text
usage: ab session kill [-h] session

end a session you cannot quit normally (your files stay; logs and the scan are kept)

positional arguments:
  session     the project whose session to tear down, or the session id itself
              (`ab session ls` shows both)

options:
  -h, --help  show this help message and exit

examples:
  ab session kill web
  ab session kill ab-claude-web-1   by session id
```

### `ab session preview`

Publish one dev-stack service of a session on 127.0.0.1 so you can reach it over ssh -L.

```text
usage: ab session preview [-h] [--port PORT] [--stop] session [SERVICE:PORT]

serve a port of a service the session started (its dev stack) on 127.0.0.1; reach it with ssh -L

positional arguments:
  session       the project whose session to preview, or the session id itself
                (`ab session ls` shows both)
  SERVICE:PORT  the dev-stack service (or container) and the port inside it,
                e.g. web:8000; omit with --stop

options:
  -h, --help    show this help message and exit
  --port PORT   host port to publish on 127.0.0.1 (default: a free one,
                printed on start)
  --stop        remove this session's previews instead of opening one

examples:
  ab session preview web web:8000
  ab session preview web web:8000 --port 18080
  ab session preview web --stop
```

### `ab session gc`

Remove containers, networks and sockets left by dead sessions (also runs after boot).

```text
usage: ab session gc [-h]

remove what dead sessions left and images nothing uses (runs by itself after a boot; backups, state and clones stay)

options:
  -h, --help  show this help message and exit

examples:
  ab session gc
```

## ab screen

### `ab screen`

tmux workspaces, one per project: agent panes (each an `ab session start`) and host shells in a layout from ~/.config/agentbox/screen.toml. The verbs mirror `ab session`.

```text
usage: ab screen [-h] <verb> ...

tmux workspaces, one per project (`ab-<project>`): an agent pane per project (a builder and optionally its reviewer) and host shells, laid out from ~/.config/agentbox/screen.toml. Detach with Ctrl-b d; the agents keep running.

positional arguments:
  <verb>
    start     open a project's workspace: agent panes (each an `ab session
              start`) and host shells in a layout, then attach to it
    attach    join a project's open workspace (from inside tmux: switch to it)
    ls        list open workspaces with their project and its live session
    kill      end a project's workspace; a session running in it is torn down
              (SIGHUP)

options:
  -h, --help  show this help message and exit

layout config (`--help` on each):
  layouts                    list the layouts available, and which one auto would pick here
  config                     print a commented starter config

examples:
  ab screen start web
  ab screen start web web-review --layout wide
  ab screen ls
  ab screen attach web
  ab screen kill web
  ab screen layouts
  ab screen config > ~/.config/agentbox/screen.toml
```

### `ab screen start`

Open a project's workspace from a layout and attach to it; both projects must be registered.

```text
usage: ab screen start [-h] [--agent {claude,omp,pi}] [--layout LAYOUT]
                       [--config FILE] [--dry-run]
                       builder [reviewer]

open a project's workspace: agent panes (each an `ab session start`) and host shells in a layout, then attach to it

positional arguments:
  builder               the builder project (registered)
  reviewer              a reviewer project (registered; a separate clone: `ab
                        project add <name> --reviews <builder>`)

options:
  -h, --help            show this help message and exit
  --agent {claude,omp,pi}
                        the agent the agent panes start (default: claude; a
                        pane's own `agent` key wins)
  --layout LAYOUT       layout name (default: the config's `default`, usually
                        auto)
  --config FILE         layout config (default: <config dir>/screen.toml)
  --dry-run             print the tmux commands, run nothing

examples:
  ab screen start web
  ab screen start web web-review --layout wide
  ab screen start web --agent omp
  ab screen start web --dry-run   print the tmux commands
```

### `ab screen attach`

Join an open workspace.

```text
usage: ab screen attach [-h] [--dry-run] project

join a project's open workspace (from inside tmux: switch to it)

positional arguments:
  project     the project whose workspace to join

options:
  -h, --help  show this help message and exit
  --dry-run   print the tmux command, run nothing

examples:
  ab screen attach web
```

### `ab screen ls`

List open workspaces, their project and the project's live session.

```text
usage: ab screen ls [-h]

list open workspaces with their project and its live session

options:
  -h, --help  show this help message and exit

examples:
  ab screen ls
```

### `ab screen kill`

End a workspace; a session running in it is torn down.

```text
usage: ab screen kill [-h] [--dry-run] project

end a project's workspace; a session running in it is torn down (SIGHUP)

positional arguments:
  project     the project whose workspace to end

options:
  -h, --help  show this help message and exit
  --dry-run   print the tmux command, run nothing

examples:
  ab screen kill web
```

### `ab screen layouts`

List the layouts in the config and which one auto picks at this width.

```text
usage: ab screen layouts [-h] [--config FILE]

list the layouts available, and which one auto would pick here

options:
  -h, --help     show this help message and exit
  --config FILE  layout config (default: <config dir>/screen.toml)

examples:
  ab screen layouts
```

### `ab screen config`

Print a commented starter config.

```text
usage: ab screen config [-h]

print a commented starter config

options:
  -h, --help  show this help message and exit

examples:
  ab screen config > ~/.config/agentbox/screen.toml
```

## ab deploy

### `ab deploy`

Start a project's live stack from a reviewed commit, on the host: checks the commit, the .env names and the LAN address, shows the diff since the last deploy, asks, then runs podman-compose from a copy of the commit in a runner whose only podman access is the deploy-mode gate. `--check` stops after the review; `--adopt-volumes` takes over a hand-run stack's volumes by name.

```text
usage: ab deploy [-h] [--lan ADDR:PORT] [--commit REF] [--yes]
                 [--adopt-volumes] [--down] [--volumes] [--check]
                 project

run a project's live stack from a git commit (on the host, not in a session)

positional arguments:
  project          the registered project to deploy

options:
  -h, --help       show this help message and exit
  --lan ADDR:PORT  this host's LAN address to publish on, and a port; stored,
                   so later deploys omit it
  --commit REF     deploy this commit instead of HEAD (a redeploy or a
                   rollback)
  --yes            from a script only: skip the prompt to redeploy the last
                   commit
  --adopt-volumes  take over the <compose_project>_* volumes of a stack you
                   ran by hand (stopped), so their data carries over; asks
                   first, deploys nothing
  --down           stop and remove the stack's containers and networks;
                   volumes stay unless --volumes
  --volumes        with --down: also delete the stack's own volumes and their
                   data (asks first)
  --check          show the review and run every check, then stop (starts
                   nothing)

Deploys the project's compose file at HEAD (commit your changes first) or --commit: it shows
what changed since the last deploy and asks first. The first deploy needs --lan. Running: podman ps --filter
label=agentbox.deploy=<project>. Settings (extra ports, binds, files): `ab project set --help`.

examples:
  ab deploy filelab --lan 192.0.2.10:8095     first deploy
  ab deploy filelab                           redeploy after new commits
  ab deploy filelab --check                   review and check only
  ab deploy filelab --commit 3f2a9c1          roll back
  ab deploy filelab --down                    stop it (data volumes stay)
```

## ab profile

### `ab profile`

```text
usage: ab profile [-h] <verb> ...

Optional. A profile (~/.config/agentbox/<agent>/profile/, a clone of your profile repo) holds the skills, sub-agents, commands and instructions every session loads read-only. Sessions put what they want to keep in the project's inbox, which nothing loads; these commands review it. See docs/PERSONALIZATION.md.

positional arguments:
  <verb>
    harvest   list what sessions put in their inboxes, unreviewed first
    promote   copy an inbox item into the profile and commit it (a profile
              cloned from a remote gets the steps to add it to that repo
              instead)
    install   install the plugins the profile's plugins.toml names (after
              changing it)
    dismiss   mark an inbox item reviewed (deletes nothing)

options:
  -h, --help  show this help message and exit

examples:
  ab profile harvest
  ab profile harvest --agent claude --all
  ab profile promote web/skills-deploy --as skills/deploy
  ab profile dismiss web/notes.md
```

### `ab profile harvest`

```text
usage: ab profile harvest [-h] [--agent {claude,omp,pi}] [--all]

list what sessions put in their inboxes, unreviewed first

options:
  -h, --help            show this help message and exit
  --agent {claude,omp,pi}
                        only this agent's profile (default: every agent)
  --all                 include items already reviewed

examples:
  ab profile harvest
  ab profile harvest --agent claude --all
```

### `ab profile promote`

```text
usage: ab profile promote [-h] [--agent {claude,omp,pi}] [--as PATH] item

copy an inbox item into the profile and commit it (a profile cloned from a remote gets the steps to add it to that repo instead)

positional arguments:
  item                  the item, as <project>/<name> (or just <name> when
                        unambiguous)

options:
  -h, --help            show this help message and exit
  --agent {claude,omp,pi}
                        whose profile (default: claude)
  --as PATH             where it goes inside the profile, e.g. skills/deploy
                        (required unless the item is plainly a skill
                        directory)

examples:
  ab profile promote web/skills-deploy --as skills/deploy
```

### `ab profile install`

Install the plugins a profile declares, in a sandbox, into the tree sessions mount read-only.

```text
usage: ab profile install [-h] [--dry-run] [--resolve] {claude,omp,pi}

install the plugins the profile's plugins.toml names (after changing it)

positional arguments:
  {claude,omp,pi}  whose plugins.toml to install (for pi: Pi packages, npm and
                   git)

options:
  -h, --help       show this help message and exit
  --dry-run        print what would be installed and the script that would
                   run; change nothing
  --resolve        print each entry's pin beside its source's latest; install
                   nothing (exit 1 if one could not be checked)

examples:
  ab profile install omp
  ab profile install claude
  ab profile install pi
  ab profile install omp --dry-run
  ab profile install omp --resolve
```

### `ab profile dismiss`

```text
usage: ab profile dismiss [-h] [--agent {claude,omp,pi}] item

mark an inbox item reviewed (deletes nothing)

positional arguments:
  item                  the item, as <project>/<name> (or just <name> when
                        unambiguous)

options:
  -h, --help            show this help message and exit
  --agent {claude,omp,pi}
                        whose profile (default: claude)

examples:
  ab profile dismiss web/notes.md
```

## ab image

### `ab image`

```text
usage: ab image [-h] <verb> ...

Optional: your own layer (a toolchain, a linter, a CLI) on top of an agent's image, built from
~/.config/agentbox/<agent>/profile/Containerfile, which must start `ARG BASE` then `FROM ${BASE}`.
A build that breaks the agent is discarded. When the agent image is rebuilt, sessions run
without your layer (and say so) until you build it again.

positional arguments:
  <verb>
    build     build your profile's Containerfile on top of the agent's harness
              image

options:
  -h, --help  show this help message and exit

examples:
  ab image build claude
  ab image build omp --force
```

### `ab image build`

```text
usage: ab image build [-h] [--force] {claude,omp,pi}

build your profile's Containerfile on top of the agent's harness image

positional arguments:
  {claude,omp,pi}  whose harness image to build on

options:
  -h, --help       show this help message and exit
  --force          rebuild even when an image for this harness and
                   Containerfile already exists

examples:
  ab image build claude
  ab image build omp --force
```

## ab keys

### `ab keys`

Manage model tokens and provider API keys; they live outside every grant and reach a session read-only as AB_KEY_<PROVIDER>.

```text
usage: ab keys [-h] <verb> ...

model credentials, kept 0600 under ~/.config/agentbox/, outside every grant. Claude Code uses a subscription token (`rotate`); other providers an API key (`set`), which sessions get as the environment variable AB_KEY_<PROVIDER>. New sessions pick up a change.

positional arguments:
  <verb>
    rotate    set or replace the Claude token: run `claude setup-token`, then
              paste it at the prompt
    set       set or replace a provider's API key (prompts; use a dedicated,
              spend-capped key)
    ls        list providers that have a key (names only, never values)
    rm        remove a provider's key (revoke it at the provider too)

options:
  -h, --help  show this help message and exit

examples:
  ab keys rotate claude
  ab keys set openai
  ab keys ls
  ab keys rm openai
```

### `ab keys rotate`

Replace the Claude subscription token.

```text
usage: ab keys rotate [-h] {claude}

set or replace the Claude token: run `claude setup-token`, then paste it at the prompt

positional arguments:
  {claude}    the agent whose token to set (only claude takes one)

options:
  -h, --help  show this help message and exit

examples:
  ab keys rotate claude
```

### `ab keys set`

Set a provider's API key (use a dedicated, spend-capped key).

```text
usage: ab keys set [-h] provider

set or replace a provider's API key (prompts; use a dedicated, spend-capped key)

positional arguments:
  provider    the provider name; its key becomes AB_KEY_<PROVIDER> in sessions
              (you are prompted for the value, which is never on the command
              line)

options:
  -h, --help  show this help message and exit

examples:
  ab keys set openai
```

### `ab keys ls`

List providers that have a key (names only, never values).

```text
usage: ab keys ls [-h]

list providers that have a key (names only, never values)

options:
  -h, --help  show this help message and exit

examples:
  ab keys ls
```

### `ab keys rm`

Remove a provider's key file.

```text
usage: ab keys rm [-h] provider

remove a provider's key (revoke it at the provider too)

positional arguments:
  provider    the provider whose key file to remove

options:
  -h, --help  show this help message and exit

examples:
  ab keys rm openai
```
