"""The short "containers in this session" block of the session notes, and the .env.dev facts every session gets."""
import unittest
from types import SimpleNamespace

from agentbox import session


def project():
    return SimpleNamespace(name="p1", root="/w/p1", observe_logs=False, reviews=None, data_ro=[], data_rw=[],
                           dev_images=[], value=lambda k: "rw", deploy_compose="", lan_addr="",
                           deploy_binds=[], deploy_ports=[], deploy_external=[])


class ContainerNotes(unittest.TestCase):
    def test_a_session_with_podman_gets_the_enforced_container_rules_first(self):
        notes = session.sandbox_notes(project(), "packages", podman_dev=True)
        block = notes[notes.index("Containers in this session"):notes.index("Podman (dev tier)")]
        for fact in ("no `docker`", "`podman-compose`", "Published ports", "host networking",
                     "`external:` networks", "http://<service>.dns.podman:<port>",
                     "say so in your summary", "instead of changing the stack"):
            with self.subTest(fact=fact):
                self.assertIn(fact, block)
        self.assertLessEqual(len(block.splitlines()), 10, block)

    def test_a_session_without_podman_does_not_get_container_rules_it_cannot_use(self):
        notes = session.sandbox_notes(project(), "packages")
        self.assertNotIn("Containers in this session", notes)
        self.assertIn("No podman or docker socket", notes)

    def test_every_session_is_told_where_env_dev_shows_and_when(self):
        for dev in (False, True):
            with self.subTest(podman_dev=dev):
                notes = session.sandbox_notes(project(), "packages", podman_dev=dev)
                self.assertIn("In each folder that has a `.env.dev`, that file appears as `.env`", notes)
                self.assertNotIn("in every folder", notes)
                self.assertIn("the real `.env` is never visible", notes)
                self.assertIn("only from the next session", notes)


if __name__ == "__main__":
    unittest.main()


class DeployNotesSayWhatTheCodeDoes(unittest.TestCase):
    """What a naive reader got wrong from the deploy notes (15 Dec 2026 review), each against the code."""

    def notes(self):
        return session.sandbox_notes(project(), "packages", podman_dev=True)

    def test_the_deploy_rules_apply_only_to_a_project_deployed_with_ab_deploy(self):
        self.assertIn("If the project's own instructions say it is deployed another way, skip this item",
                      self.notes())

    def test_a_mem_limit_is_kept_and_only_restart_swap_and_oom_are_replaced(self):
        n = self.notes()
        self.assertNotIn("the cgroup and the limits itself", n)
        self.assertIn("a `mem_limit` you write is kept", n)

    def test_a_port_without_an_address_and_unset_ports_are_explained(self):
        n = self.notes()
        self.assertIn("a port with no address (`\"8000:8000\"`) goes on the LAN address", n)
        self.assertIn("until the user sets them (`ab deploy <project> --lan ADDR:PORT`), `deploy-check` only warns", n)

    def test_restart_is_dropped_in_a_session_not_refused(self):
        self.assertIn("restart policies are dropped (not refused)", self.notes())


class DeployCheckNeedsNoCommit(unittest.TestCase):
    def test_the_notes_say_deploy_check_reads_the_working_tree_and_needs_no_commit(self):
        n = session.sandbox_notes(project(), "packages", podman_dev=True)
        self.assertIn("it reads the working tree, so it needs no commit; `ab deploy` uses only what is committed", n)
        self.assertNotIn("commit what it relies on", n)
