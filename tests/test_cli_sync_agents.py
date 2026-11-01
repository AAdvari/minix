"""Tests for Minix-managed agent guidance files (``minix sync agents``)."""

import hashlib
import importlib.metadata
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from typer.testing import CliRunner

from minix.core.cli.cli import app
from minix.core.cli.commands import agent_guidance
from minix.core.cli.commands.agent_guidance import (
    BEGIN_PREFIX,
    END_MARKER,
    ManagedBlockError,
    extract_block,
    installed_version,
    merge_managed,
    stamp,
)


def _block(body: str, version: str = "1.0.0") -> str:
    return (
        f"{BEGIN_PREFIX} (managed by `minix sync agents`, minix {version}; do not edit inside) -->\n"
        f"{body}\n"
        f"{END_MARKER}"
    )


B = _block("new rules")
OLD = _block("old rules", "0.1.0")


class ManagedBlockTests(unittest.TestCase):
    def test_merge_into_missing_file(self):
        self.assertEqual(merge_managed(None, B), B + "\n")

    def test_merge_replaces_block_keeps_surroundings(self):
        existing = "top\n" + OLD + "\nbottom"
        self.assertEqual(merge_managed(existing, B), "top\n" + B + "\nbottom")

    def test_merge_inserts_when_no_markers(self):
        self.assertEqual(merge_managed("mine\n", B), B + "\n\nmine\n")

    def test_merge_replaces_known_stale_template(self):
        stale_hash = hashlib.sha256(b"stale\n").hexdigest()
        with patch.object(agent_guidance, "KNOWN_TEMPLATE_SHA256", frozenset({stale_hash})):
            self.assertEqual(merge_managed("stale\n", B), B + "\n")

    def test_merge_crlf_preserved(self):
        existing = "a\r\n" + OLD.replace("\n", "\r\n") + "\r\nz\r\n"
        merged = merge_managed(existing, B)
        self.assertTrue(merged.startswith("a\r\n"))
        self.assertTrue(merged.endswith("\r\nz\r\n"))
        self.assertIn("new rules", merged)
        self.assertNotIn("\n", merged.replace("\r\n", ""))

    def test_extract_rejects_corrupt(self):
        for text in (END_MARKER + "\n" + B, B.replace(END_MARKER, ""), B + "\n" + B):
            with self.subTest(text=text):
                with self.assertRaises(ManagedBlockError):
                    extract_block(text)

    def test_stamp_sets_version(self):
        self.assertIn("minix 9.9.9;", stamp(B, "9.9.9"))

    def test_stamp_keeps_rest_of_header(self):
        first_line = stamp(B, "9.9.9").splitlines()[0]
        self.assertEqual(
            first_line,
            f"{BEGIN_PREFIX} (managed by `minix sync agents`, minix 9.9.9; do not edit inside) -->",
        )

    def test_installed_version_fallback(self):
        def missing(_name):
            raise importlib.metadata.PackageNotFoundError("minix")

        with patch.object(agent_guidance.importlib.metadata, "version", side_effect=missing):
            self.assertEqual(installed_version(), "0+unknown")


class SyncAgentsCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)
        self.runner = CliRunner()

    def invoke(self, *args):
        return self.runner.invoke(app, ["sync", "agents", *args])

    def project(self):
        Path("config.py").write_text("")

    def snapshot(self):
        return {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def test_creates_all_in_empty_project(self):
        self.project()
        result = self.invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertTrue(Path("AGENTS.md").is_file())
        self.assertTrue(Path("CLAUDE.md").is_file())
        self.assertTrue(Path(".claude/skills/minix/SKILL.md").is_file())
        self.assertIn("created AGENTS.md", result.output)

    def test_second_run_unchanged(self):
        self.project()
        self.invoke()
        before = self.snapshot()
        result = self.invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        lines = [line for line in result.output.splitlines() if line.strip()]
        self.assertTrue(lines)
        self.assertTrue(all(line.startswith("unchanged") for line in lines), result.output)
        self.assertEqual(self.snapshot(), before)

    def test_new_file_gets_template_text_outside_block(self):
        self.project()
        self.invoke()
        text = Path("CLAUDE.md").read_text()
        self.assertIn("@AGENTS.md", text)
        self.assertTrue(text.rstrip().endswith("## Project rules"), text)

    def test_keeps_project_text(self):
        self.project()
        Path("CLAUDE.md").write_text("# Mine\n")
        self.invoke()
        text = Path("CLAUDE.md").read_text()
        self.assertTrue(text.endswith("# Mine\n"))
        self.assertIn(END_MARKER, text)

    def test_removes_stale_skill_files(self):
        self.project()
        stale = Path(".claude/skills/minix/old.md")
        stale.parent.mkdir(parents=True)
        stale.write_text("old")
        self.invoke()
        self.assertFalse(stale.exists())

    def test_check_reports_stale_then_clean(self):
        self.project()
        result = self.invoke("--check")
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertFalse(Path("AGENTS.md").exists())
        self.assertFalse(Path(".claude").exists())
        self.invoke()
        self.assertEqual(self.invoke("--check").exit_code, 0)

    def test_refuses_outside_project(self):
        self.assertEqual(self.invoke().exit_code, 2)

    def test_missing_path(self):
        result = self.invoke("--path", "nope")
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertFalse(Path("nope").exists())

    def test_non_utf8_file_exit_2(self):
        self.project()
        Path("AGENTS.md").write_bytes("caf\xe9 rules\n".encode("latin-1"))
        for args in ((), ("--check",)):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.exit_code, 2, result.output)
                self.assertIn("AGENTS.md", result.output)

    def test_corrupt_markers_exit_2(self):
        self.project()
        Path("AGENTS.md").write_text(END_MARKER + "\n")
        result = self.invoke()
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("AGENTS.md", result.output)


class InitWritesGuidanceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        original = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, original)
        version = patch(
            "minix.core.cli.commands.init_scaffold._minix_version_constraint",
            return_value="~=0.3.0",
        )
        version.start()
        self.addCleanup(version.stop)
        self.runner = CliRunner()

    def init(self):
        result = self.runner.invoke(app, ["init", "demo", "--no-extras", "--db-driver", "postgresql"])
        self.assertEqual(result.exit_code, 0, result.output + repr(result.exception))
        return result

    def test_init_writes_guidance(self):
        self.init()
        self.assertTrue(Path("CLAUDE.md").is_file())
        self.assertTrue(Path(".claude/skills/minix/SKILL.md").is_file())
        self.assertIn(BEGIN_PREFIX, Path("AGENTS.md").read_text())

    def test_init_then_check_clean(self):
        self.init()
        result = self.runner.invoke(app, ["sync", "agents", "--check"])
        self.assertEqual(result.exit_code, 0, result.output)

    def test_init_refuses_unreadable_agents_md_before_writing(self):
        Path("AGENTS.md").write_bytes("caf\xe9\n".encode("latin-1"))
        result = self.runner.invoke(app, ["init", "demo", "--no-extras", "--db-driver", "postgresql"])
        self.assertEqual(result.exit_code, 2, result.output)
        self.assertIn("AGENTS.md", result.output)
        self.assertFalse(Path("config.py").exists())

    def test_wheel_includes_guidance(self):
        repo = Path(__file__).resolve().parents[1]
        poetry = shutil.which("poetry")
        if poetry is None:
            self.skipTest("poetry not installed")
        out = self.root / "dist"
        subprocess.run(
            [poetry, "build", "-f", "wheel", "-o", str(out)],
            cwd=repo,
            check=True,
            capture_output=True,
        )
        (wheel,) = out.glob("*.whl")
        names = zipfile.ZipFile(wheel).namelist()
        self.assertIn("minix/core/conf/project_template/CLAUDE.md", names)
        self.assertIn("minix/core/conf/project_template/.claude/skills/minix/SKILL.md", names)


if __name__ == "__main__":
    unittest.main()
