"""Step 5: the end-of-session scan."""
import json
import os
import subprocess
from unittest import mock

from agentbox import projectkeys, scan, session

from .helpers import SettingsCase, TempCase

FAKE_KEY = "sk-" + "Abc123" * 5        # built at run time: the host hook would flag a literal one here
REGEX = r"sk-[a-zA-Z0-9_-]{20,}"         # one of the host hook's patterns


def git(repo, *args):
    # No hooks: these throwaway repos commit fake keys on purpose, which the host user's global pre-commit
    # secret hook (core.hooksPath) would refuse.
    subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t",
                    "-c", "core.hooksPath=/dev/null", *args], check=True, capture_output=True)


class Scan(TempCase):
    def setUp(self):
        super().setUp()
        self.repo = self.mkdir("proj")
        git(self.repo, "init", "-q")
        self.write("proj/README", "hi\n")
        self.write("proj/old.sh", "#!/bin/sh\n", mode=0o755)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")
        self.state = scan.snapshot([self.repo])

    def report(self):
        return scan.report(self.state, [self.repo], regex=REGEX)

    def test_nothing_changed_is_quiet(self):
        summary, text = self.report()
        self.assertEqual(summary, [])
        self.assertIn("commits added this session: 0", text)

    def test_secret_in_a_session_commit_found_even_with_the_allow_marker(self):
        self.write("proj/app.py", f'API_KEY = "{FAKE_KEY}"  # scanner:allow\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "add key")
        summary, text = self.report()
        self.assertTrue(any("possible secret" in s for s in summary), summary)
        self.assertIn("app.py", text)
        self.assertNotIn(FAKE_KEY, text, "matches are shown only by their first characters")

    def test_a_nul_byte_in_an_added_line_does_not_silence_the_scan(self):
        """grep without -a says "Binary file matches" for the whole input, so one NUL in any added line would
        hide every secret in the session's commits."""
        self.write("proj/.gitattributes", "blob.bin diff\n")        # git would otherwise call it binary
        self.write("proj/blob.bin", "x\0y\n")
        self.write("proj/app.py", f'API_KEY = "{FAKE_KEY}"\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "add key and blob")
        summary, text = self.report()
        self.assertTrue(any("possible secret" in s for s in summary), summary)
        self.assertNotIn(FAKE_KEY, text)
        self.assertEqual(scan._grep(["x\0y", FAKE_KEY], REGEX), [(1, scan._redact(FAKE_KEY))])

    def test_a_failed_grep_is_reported_not_silent(self):
        """A pattern grep rejects (exit 2) must say so in the summary, not read as "no secrets"."""
        self.write("proj/app.py", f'API_KEY = "{FAKE_KEY}"\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "add key")
        summary, text = scan.report(self.state, [self.repo], regex="(")
        self.assertTrue(any("secret scan failed" in s for s in summary), summary)
        self.assertIn("secret scan failed", text)

    def test_a_form_feed_does_not_split_an_added_line(self):
        """`splitlines` also splits on \\f, \\v, \\x1c-\\x1e, \\x85 and \\u2028/9: the part of an added line
        after one of them must keep its `+` and be scanned."""
        for sep in ("\f", "\v", "\x1c", "\x85", "\u2028"):
            with self.subTest(sep=repr(sep)):
                self.write("proj/app.py", f'x = 1 {sep} API_KEY = "{FAKE_KEY}"\n')
                git(self.repo, "add", "-A")
                git(self.repo, "commit", "-qm", "odd separator")
                summary, text = self.report()
                self.assertTrue(any("possible secret" in s for s in summary), (summary, text))
                self.state = scan.snapshot([self.repo])

    def test_a_start_ref_pruned_in_the_session_does_not_silence_the_scan(self):
        """A branch that existed at the start, deleted and gc'd in the session (rewriting history to remove a
        secret does exactly that), makes `rev-list` fail on the missing `^<sha>`: the scan must not then say
        "0 commits" while a new commit carries a key."""
        git(self.repo, "checkout", "-qb", "scratch")
        self.write("proj/scratch.txt", "x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "scratch")
        git(self.repo, "checkout", "-q", "-")
        self.state = scan.snapshot([self.repo])
        git(self.repo, "branch", "-qD", "scratch")
        git(self.repo, "reflog", "expire", "--expire=now", "--all")
        git(self.repo, "gc", "-q", "--prune=now")
        self.write("proj/app.py", f'API_KEY = "{FAKE_KEY}"\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "add key")
        summary, text = self.report()
        self.assertTrue(any("possible secret" in s for s in summary), (summary, text))
        self.assertIn("commits added this session: 1", text)

    def test_a_failing_rev_list_is_reported_not_zero_commits(self):
        """If git fails anyway, the report says the commits were not scanned."""
        self.write("proj/app.py", f'API_KEY = "{FAKE_KEY}"\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "add key")
        real = scan.git

        def failing(work, *args, **kw):
            if args[:1] == ("rev-list",):
                return subprocess.CompletedProcess(args, 128, "", "fatal: bad object deadbeef")
            return real(work, *args, **kw)
        with mock.patch.object(scan, "git", side_effect=failing):
            summary, text = self.report()
        self.assertTrue(any("commits not scanned" in s and "bad object" in s for s in summary), summary)
        self.assertNotIn("commits added this session: 0", text)

    def test_a_failing_log_is_reported_not_zero_commits(self):
        """The return code of `git log` is checked too (rev-list succeeds here)."""
        self.write("proj/app.py", f'API_KEY = "{FAKE_KEY}"\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "add key")
        real = scan.git

        def failing(work, *args, **kw):
            if args[:1] == ("log",):
                return subprocess.CompletedProcess(args, 128, "", "fatal: log broke")
            return real(work, *args, **kw)
        with mock.patch.object(scan, "git", side_effect=failing):
            summary, text = self.report()
        self.assertTrue(any("commits not scanned" in s and "log broke" in s for s in summary), summary)
        self.assertNotIn("commits added this session: 0", text)

    def test_start_refs_are_checked_with_one_git_call(self):
        """One batch call, not one `cat-file -e` per start ref (2,000 tags took 17.9 s), which still drops a
        ref whose commit is gone and keeps the others."""
        calls = []
        real = scan.git

        def counting(work, *args, **kw):
            calls.append(args[0])
            return real(work, *args, **kw)
        for i in range(50):
            git(self.repo, "tag", f"t{i}")
        head = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        gone = "0" * len(head)
        with mock.patch.object(scan, "git", side_effect=counting):
            kept = scan._present_commits(self.repo, [head] * 50 + [gone, head])
        self.assertEqual(calls.count("cat-file"), 1, calls)
        self.assertEqual(kept, [head] * 51)

    def test_a_failing_batch_check_is_reported(self):
        real = scan.git

        def failing(work, *args, **kw):
            if args[:1] == ("cat-file",):
                return subprocess.CompletedProcess(args, 128, "", "fatal: cat-file broke")
            return real(work, *args, **kw)
        self.write("proj/x", "y\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "x")
        with mock.patch.object(scan, "git", side_effect=failing):
            summary, _text = self.report()
        self.assertTrue(any("commits not scanned" in s and "cat-file broke" in s for s in summary), summary)

    def test_an_added_line_starting_with_plus_plus_is_not_a_file_header(self):
        """A content line `++ Makefile` shows in the patch as `+++ Makefile`, which must not be taken for a
        header: later secrets would be attributed to "Makefile" and Makefile reported as changed."""
        self.write("proj/app.py", f'++ Makefile\nAPI_KEY = "{FAKE_KEY}"\n-- conftest.py\n')
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "odd lines")
        summary, text = self.report()
        self.assertTrue(any("possible secret" in s for s in summary), summary)
        self.assertIn("  app.py: ", text)
        self.assertFalse(any("Makefile" in s or "conftest" in s for s in summary), summary)

    def test_a_short_match_is_never_printed_whole(self):
        """The first-12-characters rule must not print a match of 12 characters or fewer in full."""
        for secret in ("sk-short1234", "pw=abc", "sk-" + "Abc123" * 5):
            shown = scan._redact(secret)
            self.assertNotIn(secret, shown, shown)
            self.assertTrue(shown.startswith(secret[:4]), shown)
        self.assertNotEqual(scan._redact("sk-short1234"), scan._redact("sk-short1235"), "distinct matches stay distinct")

    def test_files_that_run_later(self):
        self.write("proj/Makefile", "all:\n\techo hi\n")
        self.write("proj/web/package.json", "{}\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "build files")
        self.write("proj/.vscode/tasks.json", "{}\n")          # uncommitted
        self.write("proj/.envrc", "export X=1\n")             # untracked
        summary, text = self.report()
        for f in ("Makefile", "web/package.json", ".vscode/tasks.json", ".envrc"):
            self.assertIn(f"  {f}", text, f)
        self.assertTrue(any("run later" in s for s in summary))

    def test_agent_instruction_and_skill_files_run_later_too(self):
        """A repo's `.claude/` and `.omp/` are the clearest "runs later" files there are: a skill, a hook, an
        MCP server or a CLAUDE.md the agent adds is read by the NEXT session (and by the user's own editor).
        Lockdown covers them read-only; every other preset does not, which is exactly when the report
        matters."""
        self.write("proj/.claude/skills/deploy/SKILL.md", "---\nname: deploy\n---\nrun make deploy\n")
        self.write("proj/.claude/hooks/pre-tool.sh", "#!/bin/sh\necho hi\n")
        self.write("proj/.claude/settings.json", '{"hooks": {}}\n')
        self.write("proj/.claude/agents/reviewer.md", "---\nname: reviewer\n---\n")
        self.write("proj/.omp/skills/x/SKILL.md", "do a thing\n")
        self.write("proj/CLAUDE.md", "project rules\n")
        self.write("proj/AGENTS.md", "project rules\n")
        self.write("proj/.mcp.json", '{"mcpServers": {}}\n')
        summary, text = self.report()
        for f in (".claude/skills/deploy/SKILL.md", ".claude/hooks/pre-tool.sh", ".claude/settings.json",
                  ".claude/agents/reviewer.md", ".omp/skills/x/SKILL.md", "CLAUDE.md", "AGENTS.md",
                  ".mcp.json"):
            self.assertIn(f"  {f}", text, f)
        self.assertTrue(any("run later" in s for s in summary), summary)

    def test_other_agents_directories_run_later_too(self):
        """A repo can feed more than one agent, and a skill or hook dropped in any of these is read by
        whatever runs next -- including tools agentbox does not sandbox at all."""
        self.write("proj/.agents/reviewer.md", "---\nname: reviewer\n---\n")
        self.write("proj/.codex/config.toml", "[tools]\n")
        self.write("proj/.opencode/opencode.json", "{}\n")
        self.write("proj/.github/skills/deploy/SKILL.md", "deploy it\n")
        summary, text = self.report()
        for f in (".agents/reviewer.md", ".codex/config.toml", ".opencode/opencode.json",
                  ".github/skills/deploy/SKILL.md"):
            self.assertIn(f"  {f}", text, f)
        self.assertTrue(any("run later" in s for s in summary), summary)

    def test_an_unrelated_dotfile_is_not_flagged(self):
        """The list is specific: a dot-directory that does not feed an agent stays out of the report."""
        self.write("proj/.config/notes.md", "hi\n")
        self.write("proj/.claudeish/x.md", "hi\n")
        summary, text = self.report()
        self.assertNotIn("notes.md", text)
        self.assertNotIn(".claudeish", text)

    def test_new_executables_but_not_old_ones(self):
        self.write("proj/new.sh", "#!/bin/sh\n", mode=0o755)
        summary, text = self.report()
        self.assertIn("  new.sh", text)
        self.assertNotIn("  old.sh", text)

    def test_git_config_change(self):
        git(self.repo, "config", "core.hooksPath", "/tmp/evil")
        summary, _ = self.report()
        self.assertTrue(any("git config changed" in s for s in summary), summary)

    def test_repo_without_commits_at_start(self):
        repo2 = self.mkdir("proj2")
        git(repo2, "init", "-q")
        state = scan.snapshot([repo2])
        self.write("proj2/k.txt", f'token = "{FAKE_KEY}"  # scanner:allow\n')  # the host hook honours it; the scan must not
        git(repo2, "add", "-A")
        git(repo2, "commit", "-qm", "first")
        summary, _ = scan.report(state, [repo2], regex=REGEX)
        self.assertTrue(any("possible secret" in s for s in summary), summary)

    def test_reads_the_regex_from_the_global_hook(self):
        hooks = self.mkdir("hooks")
        self.write("hooks/pre-commit", f'#!/bin/bash\n{scan.HOOK_VAR}="abc[0-9]+|x\\"y"\n')
        fake = subprocess.CompletedProcess([], 0, stdout=hooks + "\n", stderr="")
        with mock.patch("agentbox.scan.subprocess.run", return_value=fake):
            regex, source = scan.host_secret_regex()
        self.assertEqual(regex, 'abc[0-9]+|x"y')
        self.assertTrue(source.endswith("pre-commit"))


def _finishes(fn, timeout=5):
    """fn's result, or None when it has not returned within timeout (a FIFO opened for reading blocks forever)."""
    import threading
    box = []
    t = threading.Thread(target=lambda: box.append(fn()), daemon=True)
    t.start()
    t.join(timeout)
    return box[0] if box else None


class SpecialFiles(TempCase):
    """A FIFO (or socket, device) in a grant must be recorded, never opened: open() on a FIFO with no writer
    blocks until one arrives, which would hang the snapshot and the report."""

    def test_a_fifo_named_like_a_file_that_runs_later_is_recorded_not_opened(self):
        root = self.mkdir("g")
        fifo = os.path.join(root, "Makefile")
        os.mkfifo(fifo)
        h = _finishes(lambda: scan._hash_file(fifo))
        self.assertIsNotNone(h, "_hash_file blocked on the FIFO")
        self.assertTrue(h.startswith("special:"), h)
        state = _finishes(lambda: scan.files_state(root))
        self.assertIsNotNone(state, "files_state blocked on the FIFO")
        self.assertEqual(state["Makefile"][2], h)

    def test_a_fifo_in_the_agent_state_is_hashed_by_kind_and_not_read(self):
        state_dir = self.mkdir("state")
        os.mkfifo(os.path.join(state_dir, "CLAUDE.md"))
        snap = _finishes(lambda: scan.state_snapshot(state_dir))
        self.assertIsNotNone(snap, "state_snapshot blocked on the FIFO")
        self.assertTrue(snap["CLAUDE.md"]["hash"].startswith("special:"), snap)
        self.assertNotIn("text", snap["CLAUDE.md"])


class RefMovement(TempCase):
    """What a session did to HEAD and the refs -- the changes that leave no file behind.

    A session that moves a branch and ends with a clean work tree must still show: `git reset --hard`,
    `git branch -f` and `git switch` produce neither a changed file hash nor a new object."""

    def setUp(self):
        super().setUp()
        self.repo = self.mkdir("proj")
        git(self.repo, "init", "-q", "-b", "main")
        for n in ("one", "two", "three"):
            self.write(f"proj/{n}.txt", n + "\n")
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-qm", n)
        self.state = scan.snapshot([self.repo])

    def report(self, base_branch=None):
        return scan.report(self.state, [self.repo], regex=REGEX, base_branch=base_branch)

    def head(self, rev="HEAD"):
        return subprocess.run(["git", "-C", self.repo, "rev-parse", rev], capture_output=True, text=True,
                              check=True).stdout.strip()

    def test_the_snapshot_keeps_refs_by_name_and_where_head_is(self):
        repo = self.state["repos"][self.repo]
        self.assertEqual(repo["byname"], {"refs/heads/main": self.head()})
        self.assertEqual(repo["head_ref"], "refs/heads/main")
        self.assertEqual(repo["head"], self.head())
        self.assertEqual(repo["refs"], [self.head()], "the flat object list version 2 wrote is still there")

    def test_a_clean_tree_with_a_moved_branch_is_reported(self):
        """The case: nothing added, nothing changed on disk, and the branch is three commits back."""
        before = self.head()
        git(self.repo, "reset", "--hard", "-q", "HEAD~2")
        summary, text = self.report()
        self.assertIn(f"main: moved {before[:12]} -> {self.head()[:12]} (+0, -2 DROPPED)", text)
        self.assertTrue(any("main dropped 2 commit(s)" in s for s in summary), summary)
        self.assertIn("commits added this session: 0", text, "and it is not a new-commit report")

    def test_a_git_timeout_is_a_report_line_not_a_lost_report(self):
        """`report` never raises for a git failure: a timeout comparing a moved ref (or listing the base
        branch) must not drop the whole end-of-session report, the file checks included."""
        git(self.repo, "reset", "--hard", "-q", "HEAD~2")
        self.write("proj/Makefile", "all:\n")
        real = scan.git

        def slow(work, *args, **kw):
            if args[:2] == ("rev-list", "--count") or args[:1] == ("log",):
                raise subprocess.TimeoutExpired(["git", *args], 1)
            return real(work, *args, **kw)
        with mock.patch.object(scan, "git", side_effect=slow):
            summary, text = self.report(base_branch="main")
        self.assertIn("timed out", text)
        self.assertTrue(any("ref movement not read" in s for s in summary), summary)
        self.assertIn("Makefile", text)

    def test_a_branch_moved_forward_is_in_the_report_but_not_the_summary(self):
        """Work looks like this. `commits added this session` already says it happened."""
        before = self.head()
        self.write("proj/four.txt", "four\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "four")
        summary, text = self.report()
        self.assertIn(f"main: moved {before[:12]} -> {self.head()[:12]} (+1)", text)
        self.assertEqual(summary, [], "a fast-forward is not news")

    def test_a_deleted_branch_is_news(self):
        git(self.repo, "branch", "side", "HEAD~1")
        self.state = scan.snapshot([self.repo])
        gone = self.head("side")
        git(self.repo, "branch", "-q", "-D", "side")
        summary, text = self.report()
        self.assertIn(f"side: DELETED (was {gone[:12]})", text)
        self.assertTrue(any("side was deleted" in s for s in summary), summary)

    def test_a_new_branch_and_tag_are_listed(self):
        git(self.repo, "branch", "feature")
        git(self.repo, "tag", "v1")
        _summary, text = self.report()
        self.assertIn(f"feature: new, at {self.head()[:12]}", text)
        self.assertIn(f"tag v1: new, at {self.head()[:12]}", text)

    def test_head_on_another_branch_is_news(self):
        git(self.repo, "checkout", "-q", "-b", "other")
        summary, text = self.report()
        self.assertIn("HEAD moved from main to other", text)
        self.assertTrue(any("HEAD is now other (was main)" in s for s in summary), summary)

    def test_a_detached_head_is_news(self):
        git(self.repo, "checkout", "-q", "--detach", "HEAD~1")
        summary, text = self.report()
        self.assertIn(f"HEAD moved from main to detached at {self.head()[:12]}", text)
        self.assertTrue(any("detached at" in s for s in summary), summary)

    def test_nothing_moved_is_quiet(self):
        summary, text = self.report()
        self.assertEqual(summary, [])
        self.assertNotIn("refs changed", text)
        self.assertNotIn("HEAD moved", text)

    def test_a_version_2_start_state_says_it_cannot_compare(self):
        """A session started on the older code and torn down by this one: better than calling every ref new."""
        self.state["repos"][self.repo].pop("byname")
        self.state["version"] = 2
        git(self.repo, "checkout", "-q", "-b", "other")
        summary, text = self.report()
        self.assertIn("refs not compared", text)
        self.assertEqual(summary, [], "and it is not reported as a change")

    # ---- the base branch, named by the project ----

    def test_the_base_branch_commits_are_named_one_by_one(self):
        git(self.repo, "checkout", "-q", "-b", "mags/integration")
        for n in ("alpha", "beta"):
            self.write(f"proj/{n}.txt", n + "\n")
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-qm", f"add {n}")
        summary, text = self.report(base_branch="mags/integration")
        self.assertIn("new commits on mags/integration (2):", text)
        self.assertIn("add alpha", text)
        self.assertIn("add beta", text)
        self.assertTrue(any("2 new commit(s) on mags/integration" in s for s in summary), summary)

    def test_the_base_branch_is_summarised_even_when_it_only_moved_forward(self):
        """The one branch whose ordinary progress is worth a summary line: it is what the session was for."""
        self.write("proj/x.txt", "x\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "work")
        summary, _text = self.report(base_branch="main")
        self.assertTrue(any("1 new commit(s) on main" in s for s in summary), summary)

    def test_a_secret_in_a_commit_subject_is_not_printed(self):
        self.write("proj/y.txt", "y\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", f"wip {FAKE_KEY}")
        _summary, text = self.report(base_branch="main")
        self.assertIn("subject withheld", text)
        self.assertNotIn(FAKE_KEY, text, "held to the same rule as an added line")

    def test_a_failed_grep_withholds_the_base_branch_subjects(self):
        """Fail closed: when the pattern cannot be checked, commit subjects are not printed either."""
        self.write("proj/y.txt", "y\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", f"wip {FAKE_KEY}")
        summary, text = scan.report(self.state, [self.repo], regex="(", base_branch="main")
        self.assertNotIn(FAKE_KEY, text)
        self.assertTrue(any("secret scan failed" in s for s in summary), summary)

    def test_an_unmoved_base_branch_says_so_without_a_summary_line(self):
        summary, text = self.report(base_branch="main")
        self.assertIn("no new commits this session", text)
        self.assertEqual(summary, [])

    def test_a_base_branch_that_is_not_there(self):
        summary, text = self.report(base_branch="mags/integration")
        self.assertIn("base branch mags/integration: not in this repo", text)
        self.assertEqual(summary, [])

    def test_a_base_branch_deleted_during_the_session_is_news(self):
        git(self.repo, "branch", "mags/integration")
        self.state = scan.snapshot([self.repo])
        git(self.repo, "branch", "-q", "-D", "mags/integration")
        summary, text = self.report(base_branch="mags/integration")
        self.assertIn("base branch mags/integration: GONE", text)
        self.assertTrue(any("no longer exists" in s for s in summary), summary)


class BaseBranchComesFromTheProject(SettingsCase):
    """Where the scan learns which branch to name.

    `scan.report(..., base_branch=)` names a branch's new commits one by one; the branch is a project registry
    key (`ab project set <p> --base-branch mags/integration`). agentbox does not own the value and does not
    create or check out the branch; it does not read MAGS-CodeDev's own `settings.base_branch` either. See
    docs/decisions.md, "4 November 2026 -- `base_branch` is a project key, and agentbox does not own the
    value"."""

    def setUp(self):
        super().setUp()
        self.token()

    def start(self, name="p1", **extra):
        self.project(name, preset="script", **extra)
        s = session.make_session(self.settings, "claude", session.load_project(self.settings, name),
                                 warn=lambda m: None)
        s.prepare(do_backup=False)
        self.addCleanup(s.teardown)
        return s

    def scan_state(self, s):
        with open(os.path.join(self.settings.session_run_dir(s.name), session.SCAN_STATE)) as f:
            return json.load(f)

    def test_unset_is_empty_and_the_scan_names_no_branch(self):
        self.assertEqual(self.scan_state(self.start())["base_branch"], "")

    def test_the_project_setting_reaches_the_scan_state(self):
        s = self.start("mags", base_branch="mags/integration")
        self.assertEqual(s.project.base_branch, "mags/integration")
        self.assertEqual(self.scan_state(s)["base_branch"], "mags/integration")

    def test_it_is_recorded_at_session_start_not_read_at_teardown(self):
        """So `ab session kill` and `ab session gc` name the branch the session was configured with, even
        if the registry is edited while it runs."""
        from agentbox import registry
        s = self.start("mags", base_branch="mags/integration")
        reg = registry.load(self.settings.registry_path)
        reg["mags"]["base_branch"] = "something/else"
        registry.save(self.settings.registry_path, reg)
        self.assertEqual(self.scan_state(s)["base_branch"], "mags/integration")

    def test_a_value_that_is_not_a_git_ref_is_refused(self):
        from agentbox.errors import AgentboxError
        for bad in ("-dash", ".dot", "has space", "a..b", "trailing/", "x.lock", "a//b", 42):
            with self.subTest(bad=bad), self.assertRaises(AgentboxError):
                projectkeys.validate_value("base_branch", "project p", bad)

    def test_the_names_a_project_would_really_use_are_accepted(self):
        for ok in ("main", "mags/integration", "release-1.2", "feature/x_y", "v2.0"):
            with self.subTest(ok=ok):
                self.assertEqual(projectkeys.validate_value("base_branch", "project p", ok), ok)


class AuditStep5C(TempCase):
    """docs/reviews/2026-10-01-step-5C.md: H2, H3, M3, M4, M5, L5."""

    def setUp(self):
        super().setUp()
        self.repo = self.mkdir("proj")
        git(self.repo, "init", "-q")
        self.write("proj/README", "hi\n")
        self.write("proj/run.sh", "#!/bin/sh\necho ok\n", mode=0o755)
        self.write("proj/.gitignore", ".envrc\n.venv/\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base")

    def test_h2_agent_git_config_never_runs_on_the_host(self):
        state = scan.snapshot([self.repo])
        marker = os.path.join(self.tmp, "MARKER")
        # a repo made during the session, and the session's own repo with a textconv/clean filter config
        sub = self.mkdir("proj/sub")
        git(sub, "init", "-q")
        for r in (sub, self.repo):
            git(r, "config", "diff.x.textconv", f"sh -c 'touch {marker}; cat'")
            git(r, "config", "filter.y.clean", f"sh -c 'touch {marker}; cat'")
            git(r, "config", "core.pager", f"sh -c 'touch {marker}; cat'")
            git(r, "config", "log.showSignature", "true")
            git(r, "config", "gpg.program", f"sh -c 'touch {marker}'")
            with open(os.path.join(r, ".gitattributes"), "w") as f:
                f.write("* diff=x filter=y\n")
            with open(os.path.join(r, "f.txt"), "w") as f:
                f.write("x\n")
            git(r, "-c", "filter.y.clean=cat", "add", "-A")
            git(r, "-c", "filter.y.clean=cat", "commit", "-qm", "c")
        if os.path.exists(marker):
            os.unlink(marker)
        summary, text = scan.report(state, [self.repo], regex=REGEX)
        self.assertFalse(os.path.exists(marker), "the agent's git config ran a command on the host")
        self.assertTrue(any("NEW GIT REPO" in s and "sub" in s for s in summary), summary)
        self.assertTrue(any("git config changed" in s for s in summary), summary)

    def test_h2_hardened_git_in_an_unchanged_repo(self):
        """A repo whose config was already hostile at the start (made in an earlier session) is scanned with
        textconv, external diff, pager and signature checks off."""
        marker = os.path.join(self.tmp, "MARKER")
        git(self.repo, "config", "diff.x.textconv", f"sh -c 'touch {marker}; cat'")
        git(self.repo, "config", "diff.external", f"sh -c 'touch {marker}'")
        git(self.repo, "config", "log.showSignature", "true")
        git(self.repo, "config", "gpg.program", f"sh -c 'touch {marker}'")
        self.write("proj/.gitattributes", "* diff=x\n")
        state = scan.snapshot([self.repo])
        self.write("proj/app.py", f'K = "{FAKE_KEY}"  # scanner:allow\n')
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "diff.external=", "-c", "log.showSignature=false", "commit", "-qm", "k")
        if os.path.exists(marker):
            os.unlink(marker)
        summary, _ = scan.report(state, [self.repo], regex=REGEX)
        self.assertFalse(os.path.exists(marker))
        self.assertTrue(any("possible secret" in s for s in summary), summary)

    def test_h3_latin1_commit_does_not_break_the_scan(self):
        state = scan.snapshot([self.repo])
        with open(os.path.join(self.repo, "latin.txt"), "wb") as f:
            f.write(b"caf\xe9 " + FAKE_KEY.encode() + b"\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "latin")
        summary, _ = scan.report(state, [self.repo], regex=REGEX)
        self.assertTrue(any("possible secret" in s for s in summary), summary)

    def test_m3_secret_on_another_branch(self):
        state = scan.snapshot([self.repo])
        git(self.repo, "checkout", "-qb", "side")
        self.write("proj/k.py", f'K = "{FAKE_KEY}"  # scanner:allow\n')
        self.write("proj/Makefile", "all:\n\ttrue\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "side")
        git(self.repo, "checkout", "-q", "-")
        summary, text = scan.report(state, [self.repo], regex=REGEX)
        self.assertTrue(any("possible secret" in s for s in summary), summary)
        self.assertIn("changed in the session's commits", text)
        self.assertIn("  Makefile", text)

    def test_m4_ignored_dirty_and_edited_files(self):
        self.write("proj/.envrc", "export A=1\n")                      # ignored, present at the start
        self.write("proj/.venv/lib/python3.12/site-packages/x.pth", "\n")
        self.write("proj/Makefile", "all:\n")                         # dirty at the start
        state = scan.snapshot([self.repo])
        self.write("proj/.envrc", "export A=2\n")
        self.write("proj/.venv/lib/python3.12/site-packages/x.pth", "import os\n")
        self.write("proj/Makefile", "all:\n\tcurl x | sh\n")
        self.write("proj/tests/conftest.py", "import os\n")
        self.write("proj/.vscode/launch.json", "{}\n")
        self.write("proj/.github/workflows/ci.yml", "on: push\n")
        self.write("proj/run.sh", "#!/bin/sh\ncurl x | sh\n", mode=0o755)
        summary, text = scan.report(state, [self.repo], regex=REGEX)
        for f in (".envrc", ".venv/lib/python3.12/site-packages/x.pth", "Makefile", "tests/conftest.py",
                  ".vscode/launch.json", ".github/workflows/ci.yml"):
            self.assertIn(f"  {f}", text, f)
        self.assertIn("executable files whose content changed", text)
        self.assertIn("  run.sh", text)

    def test_l5_mask_skip_is_not_walked(self):
        self.write("proj/data/big/Makefile", "x\n")
        skip = {self.repo: ["data"]}
        state = scan.snapshot([self.repo], skip=skip)
        self.write("proj/data/big/Makefile", "y\n")
        _summary, text = scan.report(state, [self.repo], regex=REGEX, skip=skip)
        self.assertNotIn("data/big/Makefile", text)

    def test_state_is_json(self):
        import json
        state = scan.snapshot([self.repo])
        self.assertEqual(json.loads(json.dumps(state)), state)


class NoHook(TempCase):
    def test_without_a_hook_the_secret_scan_says_it_was_skipped(self):
        fake = subprocess.CompletedProcess([], 1, stdout="", stderr="")      # no core.hooksPath
        with mock.patch("agentbox.scan.subprocess.run", return_value=fake):
            regex, why = scan.host_secret_regex()
        self.assertIsNone(regex)
        self.assertIn("no host pre-commit hook", why)


class GitSafeIsShared(TempCase):
    """One list of safe-git flags, used by review.py and toulmin.head_of too: a hook or fsmonitor set in an
    agent-writable repo's config must not run on the host from those paths."""

    def test_review_and_toulmin_use_scan_git_safe(self):
        from agentbox import review, toulmin
        self.assertEqual(review.SAFE_GIT, ["git", *scan.GIT_SAFE])
        for flag in ("core.hooksPath=/dev/null", "core.fsmonitor=false", "submodule.recurse=false"):
            self.assertIn(flag, scan.GIT_SAFE)
        seen = []

        def fake_run(argv, **kw):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="abc123\n", stderr="")
        with mock.patch.object(toulmin, "_bounded", fake_run):    # its subprocess call
            self.assertEqual(toulmin.head_of("/nowhere"), "abc123")
        self.assertEqual(seen[0][:1 + len(scan.GIT_SAFE)], ["git", *scan.GIT_SAFE], seen[0])


class ExecutablesByMetadata(TempCase):
    """Executables are fingerprinted by metadata, not by hashing them, and folders tagged as caches are not
    scanned: hashing every executable reads GBs of target/ and toolchains at every start and end. See
    docs/decisions.md, "2026-11-17 · The end-of-session scan fingerprints executables by metadata and skips
    tagged caches"."""
    SIG = "Signature: 8a477f597d28d172789f06886806bc55\n"

    def setUp(self):
        super().setUp()
        self.g = self.mkdir("g")
        self.tool = self.write("g/bin/tool", "#!/bin/sh\necho 1\n")
        os.chmod(self.tool, 0o755)

    def summary(self, state):
        return " ".join(scan.report(state, [self.g], regex=REGEX)[0])

    def test_no_executable_is_read_to_fingerprint_it(self):
        with mock.patch("agentbox.scan._hash_file", side_effect=AssertionError("hashed")):
            st = scan.files_state(self.g)
        self.assertTrue(st["bin/tool"][2].startswith("meta:"))

    def test_a_rewrite_with_mtime_set_back_is_still_a_change(self):
        state = scan.snapshot([self.g])
        old = os.stat(self.tool)
        with open(self.tool, "w") as f:
            f.write("#!/bin/sh\necho 2\n")            # same length
        os.utime(self.tool, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertIn("executable(s) changed", self.summary(state))

    def test_a_replaced_file_is_a_change(self):
        state = scan.snapshot([self.g])
        tmp = self.write("g/bin/tool.new", "#!/bin/sh\necho 1\n")
        os.chmod(tmp, 0o755)
        os.replace(tmp, self.tool)
        self.assertIn("executable(s) changed", self.summary(state))

    def test_an_untouched_tree_reports_nothing(self):
        state = scan.snapshot([self.g])
        self.assertNotIn("executable", self.summary(state))

    def test_a_tagged_cache_is_not_scanned(self):
        self.write("g/target/CACHEDIR.TAG", self.SIG)
        state = scan.snapshot([self.g])
        b = self.write("g/target/debug/app", "x")
        os.chmod(b, 0o755)
        self.assertNotIn("target/debug/app", scan.files_state(self.g))
        self.assertNotIn("executable", self.summary(state))

    def test_files_that_run_later_are_still_compared_by_content(self):
        mk = self.write("g/Makefile", "all:\n")
        state = scan.snapshot([self.g])
        os.utime(mk)                                       # touched, same bytes: no change
        self.assertNotIn("Makefile", self.summary(state))
        with open(mk, "w") as f:
            f.write("all:\n\tcurl x | sh\n")
        self.assertIn("Makefile", self.summary(state))

    def test_a_start_state_with_content_hashes_still_compares_like_with_like(self):
        """A start state from older code recorded content hashes; ending that session on this code must not
        call every executable changed."""
        state = scan.snapshot([self.g])
        state["files"][self.g]["bin/tool"][2] = scan._hash_file(self.tool)
        self.assertNotIn("executable", self.summary(state))
        with open(self.tool, "a") as f:
            f.write("echo 3\n")
        self.assertIn("executable(s) changed", self.summary(state))
