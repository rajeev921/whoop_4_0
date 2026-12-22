"""Verify the importable Tasker profile without a user's account or Google access."""
import unittest
from xml.etree import ElementTree as ET

from mobile import tasker


class ProfileTest(unittest.TestCase):
    def test_scoped_profile(self):
        tree = ET.fromstring(tasker.profile("owner@example.org", "e"*64))
        self.assertEqual(tree.findtext("Profile/Event/code"), "599")
        self.assertEqual(tree.findtext("Profile/Event/Str"), tasker.ACTION)
        self.assertEqual(tree.findtext("Profile/mid0"), tree.findtext("Task/id"))
        steps = tree.findall("Task/Action")
        self.assertEqual([int(a.findtext("code")) for a in steps],
                         [474, 327, 37, 321, 474, 38, 37, 326, 474, 38])
        self.assertEqual([a.findtext("ConditionList/Condition/rhs") for a in steps
                          if a.find("ConditionList") is not None], ["idle", "upload", "download"])
        for action in (steps[1], steps[3], steps[7]):
            self.assertEqual(action.findtext("Str[@sr='arg1']"), "owner@example.org")
            for flag in action.findall("Int"):
                self.assertEqual(flag.attrib["val"], "0")
        self.assertEqual(steps[3].findtext("Str[@sr='arg4']"), "Strap Lab Pixel Backups")
        self.assertEqual(steps[3].findtext("Str[@sr='arg8']"), "application/octet-stream")
        self.assertEqual(steps[7].findtext("Str[@sr='arg3']"), "%slfile")
        self.assertEqual(steps[7].findtext("Str[@sr='arg6']"), "%slpath")
        for index in (0, 4, 8):
            script = steps[index].findtext("Str")
            self.assertIn(tasker.URI, script)
            self.assertIn("getCacheDir()", script)
            self.assertNotIn("http", script)
            self.assertNotIn("getExternal", script)
        self.assertEqual(steps[4].findtext("Str"), steps[8].findtext("Str"))

    def test_reject_injection(self):
        for account, stamp in (("%USER@example.org", "a"*64), ("a@b.c", "../"),
                               ("a@example.org", '"bad"')):
            with self.assertRaises(ValueError):
                tasker.profile(account, stamp)
