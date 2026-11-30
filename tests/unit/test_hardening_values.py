"""Review 23 Nov, #8: `hardening._audit_values`' per-value checks had no test that reached them: every bad value
was added beside the fixed one, so the "given more than once" check refused first. These replace the fixed value
in the argv, alone, so only the per-value check can refuse it."""
import unittest

from agentbox import config, hardening
from agentbox.errors import AgentboxError

from .test_hardening import S, audit


def with_settings(**values):
    s = config.Settings(config_dir="/c", data_dir="/d", run_dir="/r", podman="podman",
                        values={**config.DEFAULTS, **values})
    return hardening.fixed_flags(s, cgroup_parent="agentbox.slice") + ["img"]


def replaced(name, value):
    argv = hardening.fixed_flags(S, cgroup_parent="agentbox.slice") + ["img"]
    out = [f"{name}={value}" if a.startswith(name + "=") else a for a in argv]
    assert out != argv and sum(a.startswith(name + "=") for a in out) == 1, (name, out)
    return out


class OneBadValueAlone(unittest.TestCase):
    def test_settings_with_a_non_limit_are_refused(self):
        for values, flag in (({"agent_pids": 0}, "--pids-limit"), ({"oom_score_adj": -500}, "--oom-score-adj")):
            with self.subTest(values=values), self.assertRaisesRegex(AgentboxError, flag):
                audit(with_settings(**values))

    def test_each_value_check_refuses_on_its_own(self):
        cases = (("--pids-limit", "0", "not a limit"), ("--pids-limit", "-1", "not a limit"),
                 ("--pids-limit", "lots", "not a limit"), ("--oom-score-adj", "-500", "must be 0 or more"),
                 ("--oom-score-adj", "x", "must be 0 or more"), ("--memory-swap", "8g", "must equal --memory"),
                 ("--memory-swap", "-1", "must equal --memory"))
        for name, value, why in cases:
            with self.subTest(flag=f"{name}={value}"), self.assertRaisesRegex(AgentboxError, why):
                audit(replaced(name, value))

    def test_good_replacements_pass(self):
        self.assertTrue(audit(replaced("--pids-limit", "100")))
        self.assertTrue(audit(replaced("--oom-score-adj", "0")))
        self.assertTrue(audit(with_settings(agent_pids=100, oom_score_adj=0)))


if __name__ == "__main__":
    unittest.main()
