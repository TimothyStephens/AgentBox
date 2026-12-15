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
                self.assertIn("in every folder", notes)
                self.assertIn("the real `.env` is never visible", notes)
                self.assertIn("only from the next session", notes)


if __name__ == "__main__":
    unittest.main()
