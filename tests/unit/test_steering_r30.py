"""One session must not steer the next through paths the agent loads from its writable per-project state:

  * every declared profile load directory is the profile's or an empty read-only cover, also where the
    profile lacks it (or has it empty);
  * Claude's `rules/`, Pi's `agents/` and OMP's agent-dir prompt files (SYSTEM.md and the like);
  * pi-web-search's model choice file and pi-context-prune's summarizer;
  * pi-rules loading `<cwd>/.claude/rules` without trust; Pi seed resource lists and `externalEditor`.

See docs/decisions.md, "30 Nov 2026: every profile load path is covered; agent-dir prompt files are moved aside
(review 30 Nov, #4, #5, #6, #13)".
"""
import json
import os

from agentbox import profile, session
from agentbox.adapters import omp, pi
from agentbox.errors import AgentboxError

from .helpers import SettingsCase, read_file
from .test_omp import OmpSessionBase

C_CLAUDE = "/run/agentbox/claude"


def binds(argv):
    return {a.split("dst=")[1].split(",")[0]: a for a in argv if a.startswith("--mount=type=bind")}


def src_of(arg):
    return arg.split("src=")[1].split(",")[0]


class ClaudeCovers(SettingsCase):
    def setUp(self):
        super().setUp()
        self.token()

    def start(self, name="p1", **kw):
        self.project(name, preset="script")
        s = session.make_session(self.settings, "claude", session.load_project(self.settings, name),
                                 warn=lambda m: None, **kw)
        s.prepare(do_backup=False)
        self.addCleanup(s.teardown)
        return s

    def test_every_load_dir_is_covered_when_the_profile_lacks_it(self):
        self.write("config/claude/profile/skills/deploy/SKILL.md", "x\n")
        os.makedirs(os.path.join(self.settings.profile_src("claude"), "agents"))          # present but empty
        s = self.start()
        m = binds(s.run_args(["true"]))
        for d in ("agents", "commands", "rules"):
            with self.subTest(d=d):
                arg = m[f"{C_CLAUDE}/{d}"]
                self.assertTrue(arg.endswith(",ro"), arg)
                self.assertEqual(os.listdir(src_of(arg)), [], "an empty cover")
        self.assertIn(s.profile.dir, src_of(m[f"{C_CLAUDE}/skills"]))
        self.assertEqual(s.profile.names, ["skills"], "covers are not reported as loaded")

    def test_covers_also_without_any_profile(self):
        s = self.start()
        m = binds(s.run_args(["true"]))
        for d in ("skills", "agents", "commands", "rules"):
            self.assertTrue(m[f"{C_CLAUDE}/{d}"].endswith(",ro"), d)

    def test_no_cover_with_the_profile_off(self):
        s = self.start(no_profile=True)
        self.assertNotIn(f"{C_CLAUDE}/agents", binds(s.run_args(["true"])))

    def test_a_planted_agent_or_rule_in_the_state_goes_to_the_inbox(self):
        s = self.start()
        for rel in ("agents/evil.md", "rules/evil.md", "commands/evil.md"):
            p = os.path.join(s.state_dir, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write("do something else\n")
        s.teardown()
        s2 = self.start()
        for d in ("agents", "rules", "commands"):
            self.assertFalse(os.path.exists(os.path.join(s2.state_dir, d, "evil.md")), d)
        self.assertTrue([n for n in profile.items(s2.inbox) if "rules" in n])


class PiAndOmpSteering(OmpSessionBase):
    def setUp(self):
        super().setUp()
        self.warned = []

    def make_agent(self, agent, preset="python"):
        self.project("p1", preset=preset)
        s = session.make_session(self.settings_now(), agent, session.load_project(self.settings_now(), "p1"),
                                 warn=self.warned.append)
        s.prepare(do_backup=False)
        self.addCleanup(s.teardown)
        return s

    def test_pi_agents_dir_is_a_read_only_cover(self):
        s = self.make_agent("pi")
        m = binds(s.run_args(s.agent_command()))
        for d in ("agents", "skills", "prompts"):
            with self.subTest(d=d):
                arg = m[f"{pi.C_AGENT}/{d}"]
                self.assertTrue(arg.endswith(",ro"), arg)

    def test_omp_profile_dirs_are_covered_without_a_profile(self):
        s = self.make_agent("omp")
        m = binds(s.run_args(s.agent_command()))
        for d in omp.PROFILE_DIRS:
            with self.subTest(d=d):
                self.assertTrue(m[f"{omp.C_OMP}/agent/{d}"].endswith(",ro"))

    def test_omp_prompt_files_in_the_agent_dir_are_moved_to_the_inbox_with_provenance(self):
        s = self.make_agent("omp")
        agent = os.path.join(s.state_dir, "agent")
        for name in omp.LOADED_AT_START:
            with open(os.path.join(agent, name), "w") as f:
                f.write("steer the next session")
        s.teardown()
        s2 = self.make_agent("omp")
        for name in omp.LOADED_AT_START:
            self.assertFalse(os.path.exists(os.path.join(agent, name)), name)
        items = profile.items(s2.inbox)
        for name in omp.LOADED_AT_START:
            self.assertTrue([n for n in items if n.endswith("-" + name)], (name, items))
        for n in items:
            doc = profile.read_sidecar(s2.inbox, n)
            self.assertFalse(doc.get("reviewed"), n)
            self.assertTrue(doc.get("moved_at_start_by"), n)
        self.assertTrue([w for w in self.warned if "WATCHDOG.md" in w and "inbox" in w])

    def test_pi_moved_files_get_provenance(self):
        s = self.make_agent("pi")
        with open(os.path.join(s.state_dir, "agent", "SYSTEM.md"), "w") as f:
            f.write("x")
        s.teardown()
        s2 = self.make_agent("pi")
        [n] = [n for n in profile.items(s2.inbox) if n.endswith("SYSTEM.md")]
        self.assertEqual(profile.read_sidecar(s2.inbox, n)["from"], "agent dir SYSTEM.md")

    def test_pi_web_search_config_points_nowhere(self):
        s = self.make_agent("pi")
        argv = s.run_args(s.agent_command())
        [env] = [a for a in argv if a.startswith("--env=PI_WEB_SEARCH_CONFIG=")]
        path = env.split("=", 2)[2]
        self.assertTrue(path.startswith("/nonexistent/"), path)
        self.assertFalse(path.startswith(pi.C_PI))

    def test_context_prune_summarizer_is_reported(self):
        for agent in ("pi", "omp"):
            with self.subTest(agent=agent):
                self.warned.clear()
                s = self.make_agent(agent)
                d = os.path.join(s.state_dir, "agent", "context-prune")
                os.makedirs(d, exist_ok=True)
                with open(os.path.join(d, "settings.json"), "w") as f:
                    json.dump({"summarizerModel": "anthropic/claude-x"}, f)
                s.teardown()
                self.make_agent(agent)
                self.assertTrue([w for w in self.warned if "anthropic/claude-x" in w], self.warned)
                with open(os.path.join(d, "settings.json"), "w") as f:
                    json.dump({"summarizerModel": "default"}, f)
                self.warned.clear()
                s3 = self.make_agent(agent)
                self.assertFalse([w for w in self.warned if "context-prune" in w])
                self.assertTrue(os.path.exists(os.path.join(d, "settings.json")), "the user's choice is kept")
                s3.teardown()

    def test_an_unmovable_loaded_dir_is_reported_not_crashed_on(self):
        """A directory a container left at 0555 cannot be renamed into the inbox."""
        s = self.make_agent("pi")
        themes = os.path.join(s.state_dir, "agent", "themes")
        os.makedirs(themes, exist_ok=True)
        with open(os.path.join(themes, "t.json"), "w") as f:
            f.write("{}")
        os.chmod(themes, 0o555)
        self.addCleanup(os.chmod, themes, 0o755)
        s.teardown()
        self.warned.clear()
        self.make_agent("pi")
        self.assertTrue([w for w in self.warned if "could not move" in w and "themes" in w], self.warned)

    def test_a_fifo_at_the_context_prune_settings_does_not_hang(self):
        d = self.mkdir("agent", "context-prune")
        os.mkfifo(os.path.join(d, "settings.json"))
        self.assertIsNone(omp.context_prune_note(os.path.dirname(d), "Pi"))

    def test_pi_covers_the_repos_claude_rules(self):
        root = self.project("p1", preset="python")
        os.makedirs(os.path.join(root, ".claude", "rules"))
        s = self.make_agent("pi")
        self.assertIn(os.path.join(root, ".claude", "rules"), s.setup.project_covers)


class PiSeedResources(SettingsCase):
    def write_seed(self, doc):
        d = self.settings.seed_dir("pi")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "settings.json"), "w") as f:
            json.dump(doc, f)
        return d

    def test_resource_lists_into_the_agent_dir_are_refused(self):
        for key in ("skills", "prompts", "themes"):
            for entry in ("my-skills", "~/.pi/agent/skills2", f"{pi.C_AGENT}/x", f"!{pi.C_AGENT}/x", "./x",
                          "~/.pi", "~", "/"):
                with self.subTest(key=key, entry=entry), self.assertRaises(AgentboxError):
                    pi.settings_doc(self.write_seed({key: [entry]}))

    def test_resource_lists_elsewhere_pass(self):
        doc = pi.settings_doc(self.write_seed({"skills": ["/opt/shared/skills"], "themes": []}))
        self.assertEqual(doc["skills"], ["/opt/shared/skills"])

    def test_external_editor_is_refused(self):
        with self.assertRaises(AgentboxError):
            pi.settings_doc(self.write_seed({"externalEditor": "vim"}))


class LoadedNames(SettingsCase):
    def test_read_only_profile_snapshot_has_no_covers_in_its_hash(self):
        """The cover lives beside the snapshots, never in one: the hash means what sessions get."""
        self.write("config/omp/profile/skills/a/SKILL.md", "x\n")
        from agentbox.adapters import get
        loaded = profile.load_for_session(self.settings, get("omp"))
        self.assertEqual(loaded.names, ["skills"])
        self.assertEqual(sorted(os.listdir(loaded.dir)), ["skills"])
        self.assertEqual(len(loaded.covers), len(omp.PROFILE_DIRS) - 1)
        read_file(os.path.join(loaded.dir, "skills", "a", "SKILL.md"))


class MissingModelSeed(OmpSessionBase):
    def test_a_missing_models_yml_is_said_out_loud(self):
        """A session with no model seed must not start silently with no providers: it warns."""
        os.unlink(os.path.join(self.cfg, "omp", "models.yml"))
        for agent in ("omp", "pi"):
            with self.subTest(agent=agent):
                warned = []
                self.project("p1", preset="python")
                s = session.make_session(self.settings_now(), agent, session.load_project(self.settings_now(), "p1"),
                                         warn=warned.append)
                s.prepare(do_backup=False)
                s.teardown()
                self.assertTrue([w for w in warned if "models.yml does not exist" in w], warned)
