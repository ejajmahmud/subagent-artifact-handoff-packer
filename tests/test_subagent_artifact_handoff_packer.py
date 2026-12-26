"""Unit tests for subagent-artifact-handoff-packer."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from subagent_artifact_handoff_packer import (
    ArtifactRef,
    HandoffInput,
    HandoffPackError,
    pack_handoff_bundle,
    strip_noisy_logs,
)
from subagent_artifact_handoff_packer.cli import main as cli_main


class TestSubagentArtifactHandoffPacker(unittest.TestCase):
    def test_strips_ansi_debug_and_duplicate_log_lines(self) -> None:
        raw = "\x1b[31mDEBUG\x1b[0m noisy\nINFO boot\nINFO boot\nERROR: failed step\n"
        cleaned, pct = strip_noisy_logs(raw)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("DEBUG", cleaned)
        self.assertIn("repeated 1x", cleaned)
        self.assertIn("ERROR: failed step", cleaned)
        self.assertGreater(pct, 0.0)

    def test_enforces_byte_and_token_caps_by_truncating_logs_first(self) -> None:
        long_logs = "\n".join(f"WARN line {i}: extra diagnostic payload padding" for i in range(60))
        inp = HandoffInput(
            task_id="t-1",
            goal="Patch bug",
            acceptance_criteria=("Tests pass",),
            context_notes="Important architectural constraint.",
            raw_logs=long_logs,
        )
        bundle = pack_handoff_bundle(inp, max_bytes=700, max_tokens=200)
        self.assertLessEqual(bundle.byte_size, 700)
        self.assertLessEqual(bundle.estimated_tokens, 200)
        self.assertIn("sanitized_logs", bundle.truncated_sections)

    def test_validates_artifact_existence_and_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "spec.md"
            existing.write_text("hello", encoding="utf-8")
            inp = HandoffInput(
                task_id="t-2",
                goal="Implement spec",
                acceptance_criteria=("Done",),
                artifacts=(ArtifactRef("spec.md", role="input", must_exist=True),),
            )
            bundle = pack_handoff_bundle(inp, workspace_root=tmp)
            self.assertTrue(bundle.artifacts[0]["exists"])

            bad = HandoffInput(
                task_id="t-3",
                goal="Implement missing",
                acceptance_criteria=("Done",),
                artifacts=(ArtifactRef("missing.md", role="input", must_exist=True),),
            )
            with self.assertRaises(HandoffPackError):
                pack_handoff_bundle(bad, workspace_root=tmp)

    def test_rejects_missing_required_fields_or_impossible_budget(self) -> None:
        with self.assertRaises(HandoffPackError):
            pack_handoff_bundle(HandoffInput(task_id="", goal="x", acceptance_criteria=("ok",)))
        with self.assertRaises(HandoffPackError):
            pack_handoff_bundle(HandoffInput(task_id="t", goal="x", acceptance_criteria=()))
        with self.assertRaises(HandoffPackError):
            pack_handoff_bundle(
                HandoffInput(task_id="t", goal="x" * 600, acceptance_criteria=("ok",)),
                max_bytes=300,
                max_tokens=100,
            )

    def test_rejects_invalid_artifact_role_and_duplicate_paths(self) -> None:
        with self.assertRaises(HandoffPackError):
            ArtifactRef("a.txt", role="invalid_role")
        dup = HandoffInput(
            task_id="t-dup",
            goal="Dup paths",
            acceptance_criteria=("ok",),
            artifacts=(ArtifactRef("dir\\a.txt"), ArtifactRef("dir/a.txt")),
        )
        with self.assertRaises(HandoffPackError):
            pack_handoff_bundle(dup)

    def test_cli_demo_and_input_file(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["--demo"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["demo"])
        self.assertEqual(len(data["bundle"]["bundle_sha256"]), 64)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "handoff.json"
            p.write_text(
                json.dumps({
                    "task_id": "t-cli",
                    "goal": "Verify CLI input",
                    "acceptance_criteria": ["Exit 0"],
                }),
                encoding="utf-8",
            )
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = cli_main(["--input", str(p)])
            self.assertEqual(rc2, 0)
            out = json.loads(buf2.getvalue())
            self.assertEqual(out["task_id"], "t-cli")
