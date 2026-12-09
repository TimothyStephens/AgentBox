"""builtrec.load: a damaged or unreadable record reads as empty, never as a traceback."""
import json
import os

from agentbox import builtrec

from .helpers import TempCase

ID = "a" * 64


class LoadNeverRaises(TempCase):
    def test_a_good_record_loads(self):
        path = self.write("built-images.json", json.dumps({"images": {ID: {"session": "s"}, "bad": {}}}))
        self.assertEqual(builtrec.load(path), {ID: {"session": "s"}})

    def test_unreadable_or_misshapen_records_are_empty(self):
        d = self.mkdir("adir")
        listy = self.write("list.json", json.dumps({"images": [ID]}))
        noperm = self.write("noperm.json", json.dumps({"images": {ID: {}}}), mode=0)
        cases = [d, listy, self.write("junk.json", "{not json"), os.path.join(self.tmp, "absent.json")]
        if os.getuid() != 0:
            cases.append(noperm)
        for path in cases:
            with self.subTest(path=os.path.basename(path)):
                self.assertEqual(builtrec.load(path), {})
