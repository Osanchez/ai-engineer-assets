"""Offline contract checks for the collection and its worked example."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SPEC = spec_from_file_location("replay", ROOT / "examples/search-race/replay.py")
replay = module_from_spec(SPEC)
SPEC.loader.exec_module(replay)

DECLARATION = re.compile(r"""^\s*(?:-\s+)?["']?((?:metadata\.)?(?:requires[-_.][\w.-]+|credits))["']?\s*:""", re.I)
VALID_DECLARATION = re.compile(r'^  (?:requires-(?:env|services|mcp|tools)|credits): "[^"\\]*[^"\\\s][^"\\]*"$')


def declaration_problems(meta):
    """Lines declaring needs or credits that are not one double-quoted line under metadata."""
    problems, seen, parent = [], set(), None
    for line in meta.splitlines():
        if re.match(r"[^\s#-]", line):
            parent = line.rstrip()
        match = DECLARATION.match(line)
        if match:
            if parent != "metadata:" or not VALID_DECLARATION.match(line) or match[1] in seen:
                problems.append(line)
            seen.add(match[1])
        elif re.match(r"metadata:\s*\{.*\b(?:requires-|credits)", line):
            problems.append(line)
    return problems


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

    def test_shared_scripts_are_identical_copies(self):
        copies = {}
        for script in ROOT.glob("*/skills/*/scripts/**/*"):
            if script.is_file() and "__pycache__" not in script.parts:
                copies.setdefault(script.name, []).append(script)
        self.assertGreater(len(copies.get("costs.py", [])), 1)
        for name, paths in copies.items():
            with self.subTest(script=name):
                different = [p.relative_to(ROOT).as_posix() for p in paths
                             if p.read_bytes() != paths[0].read_bytes()]
                self.assertEqual(different, [], "differs from " + paths[0].relative_to(ROOT).as_posix())

    def test_needs_and_credits_are_quoted_lines_under_metadata(self):
        for skill in ROOT.glob("*/skills/*/SKILL.md"):
            with self.subTest(skill=skill):
                meta = skill.read_text(encoding="utf-8").split("---", 2)[1]
                self.assertEqual(declaration_problems(meta), [])

    def test_misplaced_declarations_are_caught(self):
        self.assertEqual(declaration_problems('metadata:\n  requires-env: "A_KEY; B_KEY (optional)"\n'), [])
        for bad in ['requires-env: "A_KEY"',
                    "metadata:\n  requires-env: A_KEY",
                    "metadata:\n  requires-env: 'A_KEY'",
                    'metadata:\n  requires-env: ""',
                    "metadata:\n  requires-tools:\n    - ffmpeg",
                    "metadata:\n  credits: >\n    Someone",
                    'metadata:\n  skillport:\n    credits: "Someone"',
                    'metadata:\n  requires-key: "A_KEY"',
                    'metadata: {credits: "Someone"}',
                    'other:\n  credits: "Someone"',
                    'metadata:\n  requires-mcp: "a"\n  requires-mcp: "b"']:
            with self.subTest(meta=bad):
                self.assertEqual(len(declaration_problems(bad)), 1)

    def test_skills_own_offline_tests_pass(self):
        # Real keys and proxy settings stay out: these tests only talk to a local fake server.
        env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "LANG")
               if k in os.environ}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        folders = sorted({p.parent for p in ROOT.glob("*/skills/*/tests/test_*.py")})
        self.assertLessEqual({"game-asset-audio", "game-asset-ref", "tripo-game-asset-ref"},
                             {folder.parent.name for folder in folders})
        for folder in folders:
            with self.subTest(skill=folder.parent.name):
                run = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(folder)],
                                     cwd=folder.parent, env=env, capture_output=True, text=True, timeout=300)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertRegex(run.stderr, r"Ran [1-9]\d* tests?")
