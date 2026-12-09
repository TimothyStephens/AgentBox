"""Claude state-dir seeding is symlink-safe and the injected sandbox block is refreshed, not stacked.
The agent can write its own state dir between sessions, so a session must not
be able to make the next start follow a symlink left there to a host file the user owns."""
import json
import os
from unittest import mock

from agentbox.adapters import claude

from .helpers import SettingsCase

NOTES = "SANDBOX-NOTES-SENTINEL: you are in a sandbox."


class ClaudeStateSymlinks(SettingsCase):
    def setUp(self):
        super().setUp()
        self.state = self.mkdir("state")
        self.secret = self.write("outside/host-secret.txt", "TOPSECRET-host-file")

    def assert_secret_intact(self):
        self.assertTrue(os.path.isfile(self.secret) and not os.path.islink(self.secret))
        with open(self.secret) as f:
            self.assertEqual(f.read(), "TOPSECRET-host-file")

    def assert_real_file(self, path):
        self.assertTrue(os.path.isfile(path), f"{path} missing")
        self.assertFalse(os.path.islink(path), f"{path} is still a symlink")

    def test_a_claude_md_symlink_in_the_state_dir_is_left_alone(self):
        """CLAUDE.md is generated per session and mounted read-only from the profile, so nothing writes
        the state copy. A link an earlier session left there must still not be followed -- the migration
        that empties these paths into the inbox skips it rather than moving its target."""
        from agentbox import session
        md = os.path.join(self.state, "CLAUDE.md")
        os.symlink(self.secret, md)                       # a link the previous session left
        claude.ADAPTER.seed_state(self.settings, self.state, NOTES)
        self.assert_secret_intact()                       # not truncated, moved or overwritten
        self.assertTrue(os.path.islink(md), "left exactly as it was found")
        said = []
        with mock.patch.object(self.settings, "state_dir", lambda *a: self.state), \
             mock.patch.object(self.settings, "inbox_dir", lambda *a: self.mkdir("inbox")):
            moved = session.migrate_state_to_inbox(self.settings, "p1", claude.ADAPTER, said.append)
        self.assertEqual(moved, [], "a symlink is not migrated")
        self.assert_secret_intact()

    def test_settings_tmp_symlink_is_not_followed(self):
        path = os.path.join(self.state, "settings.json")
        os.symlink(self.secret, path + ".tmp")            # the .tmp sibling, planted as a link
        claude._merge_settings(path, {"skipDangerousModePermissionPrompt": True})
        self.assert_secret_intact()
        self.assert_real_file(path)
        with open(path) as f:
            self.assertIs(json.load(f)["skipDangerousModePermissionPrompt"], True)

    def test_settings_symlink_target_is_not_read_or_written(self):
        path = os.path.join(self.state, "settings.json")
        os.symlink(self.secret, path)
        claude._merge_settings(path, {"skipDangerousModePermissionPrompt": True})
        self.assert_secret_intact()
        self.assert_real_file(path)

    def test_claude_json_symlink_is_not_followed(self):
        path = os.path.join(self.state, ".claude.json")
        os.symlink(self.secret, path)
        claude._mark_onboarded(path, "/some/project", trusted=False)
        self.assert_secret_intact()
        self.assert_real_file(path)
        with open(path) as f:
            self.assertIs(json.load(f)["hasCompletedOnboarding"], True)


class ClaudeStateShapes(SettingsCase):
    """State a session left in the wrong shape must not crash the next start with a traceback. The agent owns
    these files, so the policy is the symlink one above: what cannot be the file is dropped and rewritten, and
    a value of the wrong type is reset, with a line saying so."""

    def setUp(self):
        super().setUp()
        self.state = self.mkdir("state")

    def onboard(self, doc):
        path = os.path.join(self.state, ".claude.json")
        with open(path, "w") as f:
            json.dump(doc, f)
        said = []
        claude._mark_onboarded(path, "/x", trusted=True, warn=said.append)
        with open(path) as f:
            return json.load(f), said

    def test_a_projects_list_is_reset_with_a_warning(self):
        doc, said = self.onboard({"projects": [], "keep": 1})
        self.assertIs(doc["projects"]["/x"]["hasTrustDialogAccepted"], True)
        self.assertEqual(doc["keep"], 1)
        self.assertTrue(any("projects" in s for s in said), said)

    def test_a_non_dict_project_entry_is_reset_and_its_siblings_kept(self):
        doc, said = self.onboard({"projects": {"/x": [], "/y": {"a": 1}}})
        self.assertIs(doc["projects"]["/x"]["hasTrustDialogAccepted"], True)
        self.assertEqual(doc["projects"]["/y"], {"a": 1})
        self.assertTrue(any("/x" in s for s in said), said)

    def test_well_formed_state_says_nothing(self):
        doc, said = self.onboard({"projects": {"/x": {"hasCompletedProjectOnboarding": False}}})
        self.assertIs(doc["projects"]["/x"]["hasCompletedProjectOnboarding"], False)
        self.assertEqual(said, [])

    def test_a_directory_at_claude_json_is_replaced(self):
        path = os.path.join(self.state, ".claude.json")
        os.makedirs(os.path.join(path, "sub"))
        claude._mark_onboarded(path, "/x", trusted=False)
        self.assertTrue(os.path.isfile(path))

    def test_a_directory_at_settings_json_is_replaced_on_merge(self):
        path = os.path.join(self.state, "settings.json")
        os.makedirs(os.path.join(path, "sub"))
        claude._merge_settings(path, {"skipDangerousModePermissionPrompt": True})
        with open(path) as f:
            self.assertIs(json.load(f)["skipDangerousModePermissionPrompt"], True)

    def test_a_directory_at_settings_json_is_replaced_by_the_profile_copy(self):
        src = self.settings.profile_src("claude")
        self.write(os.path.join(src, "settings.json"), '{"a": 1}')     # absolute: join keeps it
        os.makedirs(os.path.join(self.state, "settings.json", "sub"))
        claude.ADAPTER.seed_state(self.settings, self.state, NOTES)
        with open(os.path.join(self.state, "settings.json")) as f:
            self.assertEqual(json.load(f), {"a": 1})

    def test_a_read_only_tree_at_settings_json_is_replaced(self):
        """A 0555 folder holding a file cannot be removed by a plain rmtree."""
        path = os.path.join(self.state, "settings.json")
        os.makedirs(os.path.join(path, "ro"))
        with open(os.path.join(path, "ro", "f"), "w") as f:
            f.write("x")
        os.chmod(os.path.join(path, "ro"), 0o555)
        claude._merge_settings(path, {"skipDangerousModePermissionPrompt": True})
        with open(path) as f:
            self.assertIs(json.load(f)["skipDangerousModePermissionPrompt"], True)

    def test_a_read_only_tree_at_settings_json_is_replaced_by_the_profile_copy(self):
        src = self.settings.profile_src("claude")
        self.write(os.path.join(src, "settings.json"), '{"a": 1}')
        ro = os.path.join(self.state, "settings.json", "ro")
        os.makedirs(ro)
        with open(os.path.join(ro, "f"), "w") as f:
            f.write("x")
        os.chmod(ro, 0o555)
        claude.ADAPTER.seed_state(self.settings, self.state, NOTES)
        with open(os.path.join(self.state, "settings.json")) as f:
            self.assertEqual(json.load(f), {"a": 1})

    def test_a_claude_json_that_is_not_utf8_is_treated_as_empty(self):
        path = os.path.join(self.state, ".claude.json")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe{}")
        claude._mark_onboarded(path, "/x", trusted=True)
        with open(path) as f:
            self.assertIs(json.load(f)["projects"]["/x"]["hasTrustDialogAccepted"], True)

    def test_a_state_claude_md_that_is_not_utf8_is_not_a_copy_of_the_profile(self):
        path = os.path.join(self.state, "CLAUDE.md")
        with open(path, "wb") as f:
            f.write(b"\xff\xfe")
        self.assertFalse(claude.ADAPTER.redundant_state_copy(self.settings, "CLAUDE.md", path))


class ClaudeSandboxBlock(SettingsCase):
    """In the generated CLAUDE.md, built fresh each session from the profile's, the sandbox block appears
    once and leads, and the user's own instructions follow unmangled."""

    def md(self):
        return claude.ADAPTER.session_instructions(self.settings, NOTES)

    def profile_md(self, text):
        self.write("config/claude/profile/CLAUDE.md", text)

    def test_the_block_appears_once_however_often_it_is_generated(self):
        for _ in range(3):
            body = self.md()
            self.assertEqual(body.count("SANDBOX-NOTES-SENTINEL"), 1)
            self.assertEqual(body.count(claude.NOTES_BEGIN), 1)
            self.assertEqual(body.count(claude.NOTES_END), 1)

    def test_a_stale_block_in_the_profile_is_stripped_not_stacked(self):
        """Someone could paste a session's CLAUDE.md into the profile, block and all."""
        self.profile_md(f"{claude.NOTES_BEGIN}\nOLD NOTES\n{claude.NOTES_END}\n\nUSER-RULE-SENTINEL\n")
        body = self.md()
        self.assertEqual(body.count(claude.NOTES_BEGIN), 1)
        self.assertNotIn("OLD NOTES", body)
        self.assertEqual(body.count("USER-RULE-SENTINEL"), 1)

    def test_profile_instructions_survive_and_follow_the_notes(self):
        self.profile_md("# My project rules\nUSER-RULE-SENTINEL\n")
        body = self.md()
        self.assertEqual(body.count("USER-RULE-SENTINEL"), 1)
        self.assertEqual(body.count("SANDBOX-NOTES-SENTINEL"), 1)
        self.assertLess(body.index("SANDBOX-NOTES-SENTINEL"), body.index("USER-RULE-SENTINEL"))

    def test_no_profile_instructions_is_just_the_notes(self):
        self.assertEqual(self.md().count("SANDBOX-NOTES-SENTINEL"), 1)
        self.assertNotIn("USER-RULE", self.md())


class FreeName(SettingsCase):
    def test_the_first_name_nothing_holds_counting_a_dangling_link(self):
        from agentbox import session
        d = self.mkdir("inbox")
        self.assertEqual(session._free_name(d, "x"), os.path.join(d, "x"))
        open(os.path.join(d, "x"), "w").close()
        os.symlink(os.path.join(d, "nowhere"), os.path.join(d, "x.2"))
        self.assertEqual(session._free_name(d, "x"), os.path.join(d, "x.3"))


class ProfileFilesAreNeverDeleted(SettingsCase):
    """The state cleanup that removes a directory or link a session left at a state path never touches the
    host profile: a CLAUDE.md directory in the live profile survives session start, tree and all."""

    def test_a_claude_md_directory_in_the_profile_survives(self):
        keep = self.write("config/claude/profile/CLAUDE.md/notes.txt", "the user's own\n")
        text = claude.ADAPTER.session_instructions(self.settings, NOTES)
        self.assertIn(NOTES, text)
        self.assertTrue(os.path.isfile(keep), "the profile's CLAUDE.md directory was deleted")
        state = self.write("state/CLAUDE.md", "x\n")
        claude.ADAPTER.redundant_state_copy(self.settings, "CLAUDE.md", state)
        self.assertTrue(os.path.isfile(keep), "the profile's CLAUDE.md directory was deleted")

    def test_a_claude_md_symlink_in_the_profile_is_neither_followed_nor_removed(self):
        target = self.write("outside/t.md", "OUTSIDE\n")
        os.makedirs(self.settings.profile_src("claude"), exist_ok=True)
        link = os.path.join(self.settings.profile_src("claude"), "CLAUDE.md")
        os.symlink(target, link)
        text = claude.ADAPTER.session_instructions(self.settings, NOTES)
        self.assertNotIn("OUTSIDE", text)
        self.assertTrue(os.path.islink(link))
