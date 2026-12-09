"""Containerfile variable scoping the gate must read as the builders do, so that it checks every image a build
can use: one ENV or ARG line with several assignments (all values see the state before the line), the escape
directive inside ENV, the proxy build args in a stage ARG's default, and a client build arg that buildah takes
for FROM once some line declares it with a bare ARG."""
import unittest

from agentbox import gate

FOREIGN = "localhost/foreign"
ALPINE = "docker.io/library/alpine"


def images(text, args=None):
    return gate.dockerfile_images(text, args or {})


class SeesTheForeignImage(unittest.TestCase):
    """Each Containerfile below makes buildah (or buildkit) use `localhost/foreign`: the gate must list it
    (check_image then refuses it) or refuse the file. Listing only alpine would approve the foreign image."""

    def assertChecksForeign(self, text, args=None, instr=None):
        try:
            out = images(text, args)
        except gate.Deny:
            return
        self.assertIn(FOREIGN, [ref for _, ref in out], out)
        if instr:
            self.assertIn((instr, FOREIGN), out)

    def test_env_values_on_one_line_see_the_state_before_it(self):
        self.assertChecksForeign(
            f"FROM {ALPINE}\nENV X={FOREIGN}\nENV X={ALPINE} Y=$X\nCOPY --from=$Y /a /b\n", instr="COPY")
        self.assertChecksForeign(
            f"FROM {ALPINE}\nENV X={FOREIGN}\nENV X={ALPINE} Y=$X\nRUN --mount=type=bind,from=$Y,target=/f true\n",
            instr="RUN")

    def test_env_words_are_split_with_the_files_escape_character(self):
        # With a backtick escape, `x\` B=...` is one word to the builder (A gets it all) and B stays unset.
        self.assertChecksForeign(
            f"# escape=`\nFROM {ALPINE}\nENV A=x` B={ALPINE}\nCOPY --from=${{B:-{FOREIGN}}} /a /b\n", instr="COPY")

    def test_a_stage_arg_default_sees_the_proxy_build_args(self):
        for name in ("ftp_proxy", "FTP_PROXY", "no_proxy"):
            with self.subTest(name=name):
                self.assertChecksForeign(
                    f"FROM {ALPINE}\nARG IMG=${{{name}:-{ALPINE}}}\nCOPY --from=${{IMG}} /a /b\n",
                    {name: FOREIGN}, instr="COPY")

    def test_arg_values_on_one_line_see_the_state_before_it_for_buildah(self):
        self.assertChecksForeign(f"ARG X={FOREIGN}\nARG X={ALPINE} Y=$X\nFROM ${{Y}}\n", instr="FROM")
        self.assertChecksForeign(
            f"FROM busybox\nARG X={FOREIGN}\nARG X={ALPINE} Y=$X\nCOPY --from=$Y /a /b\n", instr="COPY")

    def test_a_build_arg_named_by_a_bare_arg_anywhere_feeds_from(self):
        self.assertChecksForeign(f"FROM ${{B:-{ALPINE}}}\nARG B\nRUN true\n", {"B": FOREIGN}, instr="FROM")


class StillReadsPlainFiles(unittest.TestCase):
    """The same constructs without the trick resolve as before."""

    def test_plain_env_and_arg_chains(self):
        self.assertEqual(images(f"FROM {ALPINE}\nENV X={ALPINE}\nENV Y=$X\nCOPY --from=$Y /a /b\n"),
                         [("FROM", ALPINE), ("COPY", ALPINE)])
        self.assertEqual(images(f"ARG X={ALPINE}\nFROM ${{X}}\n"), [("FROM", ALPINE)])

    def test_an_undeclared_build_arg_does_not_feed_from(self):
        self.assertEqual(images(f"FROM ${{B:-{ALPINE}}}\nRUN true\n", {"B": FOREIGN}), [("FROM", ALPINE)])

    def test_env_with_a_backslash_escape_splits_on_spaces(self):
        self.assertEqual(images(f"FROM {ALPINE}\nENV A=x B={ALPINE}\nCOPY --from=${{B:-{FOREIGN}}} /a /b\n"),
                         [("FROM", ALPINE), ("COPY", ALPINE)])


if __name__ == "__main__":
    unittest.main()
