"""Each install run has its own container, proxy and network names (20 Nov: a stale aardvark-dns record for
`ab-install-omp-int`, left by an interrupted install, kept every later OMP install's proxy name from resolving,
because each new network of the same name was matched to the old record)."""
import unittest

from agentbox import installer
from .helpers import SettingsCase


class UniqueInstallNames(SettingsCase):
    def test_two_runs_share_no_name(self):
        a, b = installer.Install(self.settings, "omp"), installer.Install(self.settings, "omp")
        for attr in ("name", "proxy_name", "int_net", "egr_net"):
            with self.subTest(attr=attr):
                self.assertNotEqual(getattr(a, attr), getattr(b, attr))

    def test_the_names_still_say_what_they_are(self):
        j = installer.Install(self.settings, "pi")
        self.assertTrue(j.name.startswith(f"{self.settings.name_prefix}install-pi-"))
        self.assertTrue(j.proxy_name.startswith(j.name) and j.int_net.startswith(j.name))


    def test_two_resolve_runs_share_no_name(self):
        """21 Nov review #24: `--resolve` set a fixed `<prefix>resolve-<agent>`, undoing d3ec7fc for it."""
        from unittest import mock
        names = []

        def start(job):
            names.append(job.name)
            raise RuntimeError("stop here")
        src = self.settings.profile_src("omp")
        import os
        os.makedirs(src, mode=0o700, exist_ok=True)
        with open(os.path.join(src, "plugins.toml"), "w") as f:
            f.write('[[npm]]\nname = "pi-lens"\nversion = "3.8.73"\n')
        with mock.patch.object(installer.Install, "start_infra", start), \
                mock.patch.object(installer.Install, "teardown", lambda job: None):
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    installer.resolve(self.settings, "omp")
        self.assertEqual(len(set(names)), 2, names)
        self.assertTrue(all(n.startswith(f"{self.settings.name_prefix}resolve-omp-") for n in names), names)

if __name__ == "__main__":
    unittest.main()
