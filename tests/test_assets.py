"""Offline contract checks for the collection and its worked example."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SPEC = spec_from_file_location("replay", ROOT / "examples/search-race/replay.py")
replay = module_from_spec(SPEC)
SPEC.loader.exec_module(replay)


class SearchRaceTests(unittest.TestCase):
    def test_all_completion_orders(self):
        for policy, expected in {"arrival": (1, 4), "query": (0, 3), "request": (0, 0)}.items():
            with self.subTest(policy=policy):
                simple = replay.outstanding(("ca", "cat"), policy)
                repeated = replay.outstanding(("ca", "cat", "ca"), policy)
                self.assertEqual((len(simple), len(repeated)), expected)

    def test_repeated_text_can_match_an_old_response(self):
        args = (("ca", "cat", "ca"), (2, 1, 0))
        self.assertEqual(replay.replay(*args, "query"), [2, 2, 0])
        self.assertEqual(replay.replay(*args, "request"), [2, 2, 2])

    def test_reject_partial_or_duplicate_schedules(self):
        for order in [(0, 0), (0,), (1, 2)]:
            with self.assertRaises(ValueError):
                replay.replay(("a", "b"), order, "request")


class CollectionTests(unittest.TestCase):
    def test_independent_skill_directories(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        names = set()
        for skill in ROOT.glob("*/skills/*/SKILL.md"):
            with self.subTest(skill=skill):
                name = skill.parent.name
                self.assertNotIn(name, names)
                names.add(name)
                self.assertRegex(name, r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
                self.assertLessEqual(len(name), 64)
                self.assertIn(skill.relative_to(ROOT).as_posix(), readme)
                opening, meta, body = skill.read_text(encoding="utf-8").split("---", 2)
                self.assertEqual(opening, "")
                self.assertIn("name: " + name, meta.splitlines())
                self.assertRegex(meta, r"(?m)^description: .{1,1024}$")
                self.assertIn("example", body.lower())
                ui = skill.parent / "agents/openai.yaml"
                if ui.exists():
                    self.assertIn("$" + name, ui.read_text(encoding="utf-8"))
        self.assertTrue(names)

    def test_local_links_resolve_and_skill_links_travel(self):
        for page in ROOT.rglob("*.md"):
            scope = page.parent if page.name == "SKILL.md" else ROOT
            for href in re.findall(r"\]\(([^)]+)\)", page.read_text(encoding="utf-8")):
                link = urlsplit(href)
                if link.scheme or not link.path:
                    continue
                target = (page.parent / unquote(link.path)).resolve()
                self.assertTrue(target.is_relative_to(scope), (page, href))
                self.assertTrue(target.exists(), (page, href))
