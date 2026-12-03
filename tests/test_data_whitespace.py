"""Puzzle grid bytes are data; code whitespace remains checked."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'skills/aoc-runtime/scripts'))
from repository import check_whitespace
from common import Blocked


class WhitespaceTests(unittest.TestCase):
    def test_significant_grid_padding_is_preserved(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            subprocess.run(['git', 'init', '-q', root], check=True)
            data = path / '2017/src/main/resources/inputs/Day19.txt'
            data.parent.mkdir(parents=True)
            raw = b'  |  \n  +--A  \n       \n'
            data.write_bytes(raw)
            subprocess.run(['git', '-C', root, 'add', '.'], check=True)
            check_whitespace(path)
            self.assertEqual(data.read_bytes(), raw)
            source = path / '2017/src/main/scala/Bad.scala'
            source.parent.mkdir(parents=True)
            source.write_text('val bad = 1  \n')
            subprocess.run(['git', '-C', root, 'add', '.'], check=True)
            with self.assertRaises(Blocked): check_whitespace(path)

    def test_grid_data_resembling_a_conflict_marker_is_preserved(self):
        # Regression for 2026-12-03: 2018 Day13's mine-cart maze legitimately
        # contains a run of 7+ '<' followed by whitespace, which `git diff
        # --check` flags as a "leftover conflict marker" -- a false positive
        # that has no core.whitespace opt-out, unlike trailing-whitespace
        # rejections. This blocked every gather attempt for that day.
        with tempfile.TemporaryDirectory() as root:
            path = Path(root)
            subprocess.run(['git', 'init', '-q', root], check=True)
            data = path / '2018/src/main/resources/inputs/Day13.txt'
            data.parent.mkdir(parents=True)
            raw = b'a\nb\n<<<<<<< foo\nc\n'
            data.write_bytes(raw)
            subprocess.run(['git', '-C', root, 'add', '.'], check=True)
            check_whitespace(path)
            self.assertEqual(data.read_bytes(), raw)
