"""Guards against the drift the original design suffered from: progress.json
being written outside the sanctioned path (docs/2026-11-25_refactor-analysis.md
"Bad" finding -- nothing stopped a future script from writing it directly).

The sanctioned sites may write `.aoc/progress.json`:
  - repository.save_progress() -- the legacy serial projector.
  - integrator.py -- the sole projector for parallel day branches.
  - operators/aoc.py's audited, human-approved destructive-recovery reset
    (requires an explicit approval hash, takes a backup, resets to an empty
    schema-valid baseline and defers population to reconciliation).
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWED_WRITERS = {
    "skills/aoc-runtime/scripts/repository.py",
    "skills/aoc-runtime/scripts/integrator.py",
    "operators/aoc.py",
}
WRITE_CALL = re.compile(r"write_json\(|\.write_text\(|\.write_bytes\(")


class ProgressIntegrityTests(unittest.TestCase):
    def test_parallel_day_paths_do_not_use_serial_progress_writer(self):
        for name in ('parallel_controller.py', 'parallel_entry.py', 'native_repository.py'):
            text = (ROOT / 'skills/aoc-runtime/scripts' / name).read_text()
            self.assertNotIn('save_progress', text)
            self.assertNotIn('write_progress', text)

    def test_only_sanctioned_code_writes_progress_json(self):
        offenders = []
        for path in ROOT.rglob("*.py"):
            relative = path.relative_to(ROOT)
            rel = str(relative)
            # Hidden worktrees are local scratch copies, not package sources.
            if any(part.startswith(".") for part in relative.parts[:-1]):
                continue
            if rel.startswith("tests/") or rel in ALLOWED_WRITERS:
                continue
            text = path.read_text()
            if "progress.json" in text and WRITE_CALL.search(text):
                offenders.append(rel)
        self.assertEqual(offenders, [],
            f"Unsanctioned progress.json write site(s): {offenders}")


if __name__ == "__main__":
    unittest.main()
