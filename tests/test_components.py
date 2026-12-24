import os
import tempfile
import unittest
from pathlib import Path

from fakes import group, item, make_package
from xwa_drydock.components import change, choices, review, selected_components
from xwa_drydock.errors import XwaError
from xwa_drydock.package import Package


class ComponentsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def load(self, *groups, components=None, **options):
        if components is None:
            components = {i["Key"]: {"f": "x"} for g in groups for i in g["Items"] if i["Key"]}
        package = Package(make_package(self.folder / "p.zip", list(groups), components, **options))
        self.addCleanup(package.close)
        return package, choices(package)

    def on(self, items):
        return [choice.item.key for choice in items if choice.selected]

    def test_defaults(self):
        _, items = self.load(
            group([item("A"), item("B", selected=False), item("C", fixed=True)]),
            group([item("D"), item("E"), item("F", selected=False)], switch=True),
            group([item("G", fixed=True)], visibility="HIDE"))
        self.assertEqual(self.on(items), ["A", "C", "E", "G"])
        self.assertEqual([choice.item.key for choice in items if choice.locked], ["C", "G"])
        self.assertTrue(items[-1].hidden)

    def test_change(self):
        _, items = self.load(
            group([item("A"), item("B", selected=False)]),
            group([item("D"), item("E", selected=False)], switch=True),
            group([item("G", selected=False)], visibility="hide"))
        change(items, ["b", "E", "g"], ["a"])
        self.assertEqual(self.on(items), ["B", "E", "G"])
        change(items, [], ["e", "e"])
        self.assertEqual(self.on(items), ["B", "G"])

    def test_same_key_in_several_groups(self):
        _, items = self.load(group([item("A", selected=False)]),
                             group([item("B"), item("a", selected=False)], switch=True), components={"A": {}})
        change(items, ["A"], [])
        self.assertEqual(self.on(items), ["A", "a"])
        self.assertEqual(len(selected_components(items)), 1)

    def test_refused_changes_change_nothing(self):
        _, items = self.load(
            group([item("Alpha"), item("Fixed", fixed=True), item("Never", selected=False, fixed=True)]),
            group([item("D"), item("E", selected=False), item("F", selected=False)], switch=True),
            group([item("L", fixed=True), item("M", selected=False)], switch=True))
        for turn_on, turn_off in ((["E"], ["fixed"]), (["never"], ["Alpha"]), (["E", "F"], []), (["M"], []),
                                  (["E", "x"], []), (["E"], ["e"]), ([], [""])):
            with self.subTest(on=turn_on, off=turn_off), self.assertRaises(XwaError):
                change(items, turn_on, turn_off)
            self.assertEqual(self.on(items), ["Alpha", "Fixed", "D", "L"])
        with self.assertRaisesRegex(XwaError, "Did you mean Alpha"):
            change(items, ["alpa"], [])

    def test_review_of_a_normal_package(self):
        package, items = self.load(group([item("A"), item("")]), group([item("B")], switch=True, visibility="k"))
        self.assertEqual(review(package, items), [])

    def test_review(self):
        cases = {
            "several defaults": [group([item("A"), item("B")], switch=True)],
            "no default": [group([item("A", selected=False)], switch=True), group([item("B")])],
            "VisibilityKey": [group([item("A")], switch=True, visibility="k"),
                              group([item("B")], switch=True, visibility="K")],
        }
        for text, groups in cases.items():
            with self.subTest(text):
                warnings = review(*self.load(*groups))
                self.assertEqual(len(warnings), 1, warnings)
                self.assertIn(text, warnings[0])

    def test_hidden_groups_follow_their_defaults(self):
        """The real packages keep their ships, missions and effects in fixed groups with the key "hide"."""
        package, items = self.load(
            group([item("Core", fixed=True)]),
            group([item("Ships", fixed=True)], visibility="hide"),
            group([item("Extra", selected=False)], visibility="hide"),
            group([item("X"), item("Y", selected=False)], switch=True, visibility="hide"),
            group([item("Z")], switch=True, visibility="hide"))
        self.assertEqual(self.on(items), ["Core", "Ships", "X", "Z"])
        self.assertEqual([choice.hidden for choice in items], [False, True, True, True, True, True])
        self.assertEqual(review(package, items), [])
        with self.assertRaisesRegex(XwaError, "is fixed"):
            change(items, [], ["Ships"])

    def test_missing_zip_and_other_game(self):
        package, items = self.load(group([item("A"), item("B")]), components={"A": {}},
                                   extra={"validateTieFighterDirectory": True})
        self.assertIsNone(items[1].component)
        warnings = review(package, items)
        self.assertIn("TIE Fighter", warnings[0])
        self.assertIn("no zip for 1 of the selected components: B.", warnings[1])
        self.assertEqual(len(warnings), 2)

    def test_many_missing_zips_are_one_warning(self):
        warnings = review(*self.load(group([item(key) for key in "ABCDEF"]), components={"A": {}}))
        self.assertEqual(warnings, ["The package has no zip for 5 of the selected components: B, C, D and 2 more. "
                                    "They are left out."])

    def test_tiny_share(self):
        package, items = self.load(group([item("A"), item("B", selected=False)]),
                                   components={"A": {}, "B": {"x": os.urandom(5000)}})
        self.assertIn("Only", review(package, items)[0])
        change(items, ["B"], [])
        self.assertEqual(review(package, items), [])


if __name__ == "__main__":
    unittest.main()
