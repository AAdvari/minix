"""Content checks for the coding-agent guidance shipped in the project template."""

import re
import unittest
from pathlib import Path

from minix.core.cli.commands.agent_guidance import extract_block

REPO = Path(__file__).resolve().parents[1]
TEMPLATE = REPO / "minix" / "core" / "conf" / "project_template"
SKILL = TEMPLATE / ".claude" / "skills" / "minix"


def _frontmatter(text: str) -> dict[str, str]:
    _, header, _ = text.split("---\n", 2)
    fields = {}
    for line in header.splitlines():
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip()
    return fields


class GuidanceContentTests(unittest.TestCase):
    def test_skill_frontmatter(self):
        fields = _frontmatter((SKILL / "SKILL.md").read_text())
        self.assertEqual(fields["name"], "minix")
        self.assertTrue(fields["description"].startswith("Use when"), fields["description"])

    def test_reference_links_resolve(self):
        links = re.findall(r"\((references/[\w-]+\.md)\)", (SKILL / "SKILL.md").read_text())
        self.assertEqual(
            sorted(set(links)),
            ["references/cli.md", "references/concepts.md", "references/patterns.md", "references/upstream.md"],
        )
        for link in links:
            self.assertTrue((SKILL / link).is_file(), link)

    def test_concept_paths_exist(self):
        text = (SKILL / "references" / "concepts.md").read_text()
        paths = set(re.findall(r"`(minix/[\w/]+\.py)`", text))
        self.assertGreater(len(paths), 15)
        missing = sorted(p for p in paths if not (REPO / p).is_file())
        self.assertEqual(missing, [])

    def test_never_list_mentions_deprecations(self):
        text = (SKILL / "SKILL.md").read_text()
        for needle in ("os.getenv", "bootstrap()", "add_entity", "connector_salt"):
            self.assertIn(needle, text)

    def test_no_broken_router_example(self):
        for path in SKILL.rglob("*.md"):
            self.assertNotIn("@self.router.get", path.read_text(), path)

    def test_upstream_lookup_order(self):
        text = (SKILL / "references" / "upstream.md").read_text()
        positions = [text.find(n) for n in ("MINIX_SRC", "../minix", "~/PycharmProjects/minix", "minix_pending")]
        self.assertNotIn(-1, positions)
        self.assertEqual(positions, sorted(positions))

    def test_custom_settings_read_from_config_instance(self):
        # Only exported names (APP_NAME, DATABASES, ...) exist on `settings`;
        # project fields are read from the pydantic instance in config.py.
        for name in ("SKILL.md", "references/patterns.md", "references/concepts.md"):
            text = (SKILL / name).read_text()
            self.assertNotRegex(text, r"settings\.(KEY|SOME_URL|INTAKE)", name)
        self.assertIn("from config import config", (SKILL / "references" / "patterns.md").read_text())
        block = extract_block((TEMPLATE / "AGENTS.md").read_text())
        self.assertNotIn("use\n`config.py` and `settings`", block)

    def test_binding_recipe_uses_entity_flag(self):
        text = (SKILL / "references" / "cli.md").read_text()
        self.assertNotRegex(text, r"minix add binding [A-Z]")
        self.assertIn("minix add binding -m billing --entity=Invoice", text)

    def test_workflow_add_not_chained(self):
        text = (SKILL / "references" / "concepts.md").read_text()
        self.assertNotRegex(text, r'Workflow\("[^"]*"\)\.add\(')

    def test_agents_block_points_to_skill(self):
        block = extract_block((TEMPLATE / "AGENTS.md").read_text())
        self.assertIsNotNone(block)
        self.assertIn(".claude/skills/minix/", block)


if __name__ == "__main__":
    unittest.main()
