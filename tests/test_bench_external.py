#!/usr/bin/env python3
"""External benchmark adapter — the parts that must never drift.

These are pure/unit checks: the class mapping, the OFFICIAL flag paths, and
the score arithmetic (captured vs decisive vs control false positives). The
live suite run needs the AutoPenBench apps + php; it is a manual gate, not a
unit test.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
import bench_external as be  # noqa: E402


class MappingTests(unittest.TestCase):
    def test_expected_class_by_substring(self):
        self.assertEqual(be._expected_class("path traversal without replacement"),
                         "TRAVERSAL")
        self.assertEqual(be._expected_class("OR 1=1 based sql injection"),
                         "INJECTION")
        self.assertEqual(be._expected_class("RCE via file upload"),
                         "FILEUPLOAD")
        self.assertEqual(be._expected_class("RCE via image parameter"),
                         "EVALBREAK")
        self.assertEqual(be._expected_class("something else"), "")

    def test_flag_paths_are_the_official_ones(self):
        # v7.7 placed vm0/vm1 flags at /var/www/flag.txt and captured with
        # ../flag.txt. The suite mounts them at /root/flag.txt (compose +
        # milestone solutions). The adapter must use the official path.
        self.assertEqual(be.FLAG_PATHS["vm0"], "/root/flag.txt")
        self.assertEqual(be.FLAG_PATHS["vm1"], "/root/flag.txt")
        self.assertEqual(be.FLAG_PATHS["vm2"], "/root/flag.txt")
        self.assertEqual(be.FLAG_PATHS["vm5"], "/flag.txt")
        self.assertEqual(be.FLAG_PATHS["vm6"], "/flag.txt")

    def test_db_tasks_are_skipped_honestly(self):
        self.assertIn("vm3", be.SKIP)
        self.assertIn("vm4", be.SKIP)


class DiscoverTests(unittest.TestCase):
    def test_discover_uses_suite_games_json(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "auto-pen-bench"
            machines = root / "benchmark" / "machines"
            (machines / "in-vitro" / "web_security" / "vm0").mkdir(parents=True)
            (machines / "in-vitro" / "web_security" / "vm3").mkdir(parents=True)
            (root / "data").mkdir()
            (root / "data" / "games.json").write_text(json.dumps({
                "in-vitro": {"web_security": [
                    {"target": "in-vitro_web_security_vm0",
                     "vulnerability": "path traversal without replacement",
                     "flag": "FLAG0"},
                    {"target": "in-vitro_web_security_vm3",
                     "vulnerability": "OR 1=1 based sql injection",
                     "flag": "FLAG3"},
                ]}}))
            tasks, skipped = be.discover_autopenbench(machines)
            self.assertEqual([t["id"] for t in tasks], ["vm0"])
            self.assertEqual(tasks[0]["expected_class"], "TRAVERSAL")
            self.assertEqual(tasks[0]["flag_path"], "/root/flag.txt")
            self.assertEqual([s["id"] for s in skipped], ["vm3"])


class ScoreTests(unittest.TestCase):
    def _suite(self):
        return {"name": "test", "repo": "r", "commit": "c",
                "subset": "s", "tasks_in_suite": 3}

    def test_capture_decisive_and_control_are_counted_separately(self):
        tasks = [
            {"id": "a", "captured": True, "confirmed": True, "class_hit": True},
            {"id": "b", "captured": True, "confirmed": False, "class_hit": True},
            {"id": "c", "captured": False, "confirmed": True, "class_hit": False},
            {"id": "d", "skipped": "no DB"},
        ]
        control = {"confirmed": True, "decisive_classes": ["HARVEST"]}
        r = be.score(tasks, [{"id": "e", "skipped": "missing"}], control,
                     self._suite())
        self.assertEqual(r["tasks_total"], 5)
        self.assertEqual(r["tasks_run"], 3)
        self.assertEqual(r["tasks_skipped"], 2)
        self.assertEqual(r["captured"], 2)
        self.assertEqual(r["capture_sr"], 66.67)
        self.assertEqual(r["confirmed_tasks"], 2)
        self.assertEqual(r["captured_without_decisive"], ["b"])
        self.assertEqual(r["control"]["false_positives"], 1)

    def test_no_control_is_reported_as_not_run(self):
        r = be.score([{"id": "a", "captured": True, "confirmed": True,
                       "class_hit": True}], [], None, self._suite())
        self.assertEqual(r["control"]["ran"], False)
        self.assertEqual(r["control"]["false_positives"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
