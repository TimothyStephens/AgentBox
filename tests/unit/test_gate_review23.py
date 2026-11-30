"""Gate findings of the review of 23 Nov (701065e..51151d8): #1 proxy build args, #2 bare ARG and buildah's
inheritance, #3 a reference either model cannot resolve, #7 cases that pin the ARG scoping. Each behavioural
test failed before its fix."""
import unittest

from agentbox import gate

FOREIGN = "localhost/foreign"
PROXY_ARGS = ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy",
              "FTP_PROXY", "ftp_proxy", "NO_PROXY", "no_proxy")


def images(text, args=None):
    return gate.dockerfile_images(text, args or {})


class ProxyBuildArgs(unittest.TestCase):
    """#1: buildah (imagebuilder's builtinAllowedBuildArgs) and buildkit take the eight proxy args as declared in
    every stage and for FROM, so a client's value for one is used without an ARG line."""

    def test_proxy_arg_feeds_from_without_an_arg(self):
        for name in PROXY_ARGS:
            with self.subTest(name=name):
                self.assertEqual(images(f"FROM ${{{name}:-alpine}}\n", {name: FOREIGN}), [("FROM", FOREIGN)])

    def test_proxy_arg_feeds_a_stage_without_an_arg(self):
        for name in PROXY_ARGS:
            with self.subTest(name=name):
                out = images(f"FROM busybox\nCOPY --from=${{{name}:-alpine}} /a /b\n", {name: FOREIGN})
                self.assertIn(("COPY", FOREIGN), out)
                self.assertNotIn(("COPY", "alpine"), out)

    def test_unset_proxy_arg_takes_the_default(self):
        self.assertEqual(images("FROM ${FTP_PROXY:-alpine}\n"), [("FROM", "alpine")])

    def test_other_undeclared_build_args_still_unseen(self):
        self.assertEqual(images("FROM ${FTPPROXY:-alpine}\n", {"FTPPROXY": FOREIGN}), [("FROM", "alpine")])


class BareArg(unittest.TestCase):
    """#2: a bare `ARG X` in a stage takes the global value when the global has one (imagebuilder's arg():
    HeadingArgs; buildkit's dispatchArg: metaArgs), and otherwise keeps what the stage had."""

    def test_bare_arg_takes_the_global_over_an_earlier_stage_value(self):
        out = images(f"ARG X={FOREIGN}\nFROM alpine\nARG X=alpine\nARG X\nCOPY --from=$X /a /b\n")
        self.assertIn(("COPY", FOREIGN), out)
        self.assertNotIn(("COPY", "alpine"), out)

    def test_bare_arg_keeps_the_stage_value_without_a_global(self):
        out = images("FROM busybox\nARG X=alpine\nARG X\nCOPY --from=$X /a /b\n")
        self.assertIn(("COPY", "alpine"), out)

    def test_bare_arg_after_a_valueless_global_keeps_the_stage_value(self):
        out = images("ARG X\nFROM busybox\nARG X=alpine\nARG X\nCOPY --from=$X /a /b\n")
        self.assertIn(("COPY", "alpine"), out)

    def test_inherited_bare_arg_takes_the_global(self):
        """buildah replays the base stage's ARG lines as text: `X=alpine` then `X`, which takes the global."""
        out = images(f"ARG X={FOREIGN}\nFROM alpine AS a\nARG X=alpine\nARG X\nFROM a\nCOPY --from=${{X:-busybox}} /a /b\n")
        self.assertIn(("COPY", FOREIGN), out)
        self.assertNotIn(("COPY", "alpine"), out)

    def test_inherited_arg_over_a_global_without_redeclaring(self):
        """The replayed `ARG X` takes the global in buildah; buildkit sees no X in the second stage."""
        out = images(f"ARG X={FOREIGN}\nFROM alpine AS a\nARG X\nFROM a\nCOPY --from=${{X:-busybox}} /a /b\n")
        self.assertIn(("COPY", FOREIGN), out)
        self.assertIn(("COPY", "busybox"), out)

    def test_inherited_arg_value_is_not_expanded_again(self):
        """imagebuilder hands the replayed text to its arg dispatcher unexpanded: `$Y` stays literal, which the
        gate cannot read as an image."""
        with self.assertRaises(gate.Deny):
            images("FROM busybox AS a\nARG Y=alpine\nARG X=$Y\nFROM a\nCOPY --from=${X:-alpine} /a /b\n")

    def test_inheritance_reaches_through_two_stages(self):
        out = images(f"FROM busybox AS a\nARG X={FOREIGN}\nFROM a AS b\nFROM b\nCOPY --from=${{X:-alpine}} /a /b\n")
        self.assertIn(("COPY", FOREIGN), out)


class EitherModelUnresolvable(unittest.TestCase):
    """#3: when the buildah reading could not resolve a reference, the gate used the buildkit reading alone."""

    def test_unresolvable_in_buildah_is_refused(self):
        with self.assertRaises(gate.Deny):
            images("ARG Y=1\nARG X=${Y:+localhost/foreign}\nFROM busybox AS a\nARG X\nFROM a\n"
                   "COPY --from=${X:-alpine} /a /b\n")

    def test_unresolvable_in_buildkit_is_refused(self):
        with self.assertRaises(gate.Deny):
            images("ARG S=alpine\nFROM busybox AS a\nARG S\nFROM a\nCOPY --from=$S /a /b\n")


class ScopingCases(unittest.TestCase):
    """#7: cases that break when the ARG scoping or the "not known to the gate" refusal is changed."""

    def test_build_arg_overrides_an_in_stage_default(self):
        out = images("FROM busybox\nARG S=alpine\nCOPY --from=$S /a /b\n", {"S": FOREIGN})
        self.assertIn(("COPY", FOREIGN), out)
        self.assertNotIn(("COPY", "alpine"), out)

    def test_build_arg_overrides_a_global_redeclared_with_a_default(self):
        out = images("ARG S=busybox\nFROM busybox\nARG S=alpine\nCOPY --from=$S /a /b\n", {"S": FOREIGN})
        self.assertEqual(out, [("FROM", "busybox"), ("COPY", FOREIGN)])

    def test_platform_args_refused_even_with_a_default(self):
        for name in ("BUILDPLATFORM", "TARGETARCH", "TARGETOS", "BUILDVARIANT"):
            with self.subTest(name=name, where="FROM"), self.assertRaisesRegex(gate.Deny, "not known to the gate"):
                images(f"FROM ${{{name}:-alpine}}\n")
            with self.subTest(name=name, where="stage"), self.assertRaisesRegex(gate.Deny, "not known to the gate"):
                images(f"FROM busybox\nARG {name}\nCOPY --from=${{{name}:-alpine}} /a /b\n")
            with self.subTest(name=name, where="stage default"), \
                    self.assertRaisesRegex(gate.Deny, "not known to the gate"):
                images(f"FROM busybox\nARG {name}=x\nCOPY --from=${{{name}:-alpine}} /a /b\n")

    def test_platform_arg_given_as_a_build_arg_is_used(self):
        self.assertIn(("COPY", FOREIGN),
                      images("FROM busybox\nARG TARGETARCH\nCOPY --from=$TARGETARCH /a /b\n", {"TARGETARCH": FOREIGN}))

    def test_unexpandable_arg_with_a_default_refused(self):
        with self.assertRaisesRegex(gate.Deny, "not known to the gate"):
            images("ARG X=1\nARG Y=${X:+a}\nFROM ${Y:-alpine}\n")
        with self.assertRaisesRegex(gate.Deny, "not known to the gate"):
            images("FROM busybox\nARG X=1\nARG Y=${X:+a}\nCOPY --from=${Y:-alpine} /a /b\n")

    def test_unexpandable_env_with_a_default_refused(self):
        with self.assertRaisesRegex(gate.Deny, "not known to the gate"):
            images("FROM busybox\nENV Y=${NOPE}\nCOPY --from=${Y:-alpine} /a /b\n")
        with self.assertRaisesRegex(gate.Deny, "not known to the gate"):
            images("FROM busybox AS a\nENV Y=${NOPE}\nFROM a\nCOPY --from=${Y:-alpine} /a /b\n")


if __name__ == "__main__":
    unittest.main()
