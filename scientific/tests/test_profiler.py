"""
GridPulse — Stage 7C.2 / 7C.8 Performance Profiler Schema & Isolation Tests
All fixtures are strictly SYNTHETIC.
Does NOT assert machine-specific wall-clock thresholds.
"""

import json
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scientific.benchmarks.profiler import (
    BENCHMARK_SCHEMA_VERSION,
    _distribution_stats_ms,
    _run_size_in_subprocess,
    main as profiler_main,
    run_profiler,
)


class TestScientificProfilerStage7C(unittest.TestCase):
    def test_distribution_stats_math(self) -> None:
        stats = _distribution_stats_ms([10.0, 20.0, 30.0, 40.0, 50.0])
        self.assertEqual(stats["unit"], "ms")
        self.assertEqual(stats["count"], 5)
        self.assertEqual(stats["median"], 30.0)
        self.assertEqual(stats["mean"], 30.0)
        self.assertEqual(stats["min"], 10.0)
        self.assertEqual(stats["max"], 50.0)
        self.assertEqual(stats["p95"], 50.0)

    def test_profiler_validation_rejects_invalid_args(self) -> None:
        with self.assertRaises(ValueError):
            run_profiler([])
        with self.assertRaises(ValueError):
            run_profiler([0])
        with self.assertRaises(ValueError):
            run_profiler([10], warmups=-1)
        with self.assertRaises(ValueError):
            run_profiler([10], repeats=0)
        with self.assertRaises(ValueError):
            run_profiler([10], worker_timeout_seconds=0)

    def test_profiler_isolated_subprocess_schema_and_labels(self) -> None:
        report = run_profiler([15, 25], warmups=0, repeats=1, isolate_processes=True)
        self.assertEqual(report["schema_version"], BENCHMARK_SCHEMA_VERSION)
        self.assertTrue(report["isolated_worker_processes"])
        self.assertTrue(report["is_synthetic"])
        self.assertIn("NOT FIELD-VALIDATED", report["disclaimer"])
        self.assertEqual(len(report["results"]), 2)

        for entry in report["results"]:
            self.assertEqual(entry["schema_version"], BENCHMARK_SCHEMA_VERSION)
            self.assertTrue(entry["worker_orchestration"]["isolated_subprocess"])
            self.assertGreater(entry["worker_orchestration"]["worker_total_wall_ms"], 0.0)

            mem = entry["memory"]
            self.assertEqual(mem["rss_scope"], "ISOLATED_WORKER_PROCESS")
            self.assertGreater(mem["tracemalloc_peak_mib"], 0.0)
            self.assertIn("NOT total process RSS", mem["tracemalloc_note"])
            self.assertIn("NOT an isolated single pipeline-call peak", mem["rss_note"])
            self.assertNotIn("rss_peak_mib", mem)  # misleading legacy name removed
            if mem["rss_available"]:
                self.assertGreater(mem["rss_before_working_set_mib"], 0.0)
                self.assertGreater(mem["rss_after_working_set_mib"], 0.0)
                self.assertGreater(mem["rss_worker_process_peak_working_set_mib"], 0.0)
            else:
                self.assertIsNone(mem["rss_after_working_set_mib"])
                self.assertIsNotNone(mem["rss_unavailable_reason"])

            timings = entry["timings_ms"]
            for key in (
                "json_ingest",
                "csv_ingest",
                "validation",
                "electrical_features",
                "loading",
                "phase_imbalance",
                "thermal_step_loop",
                "anomaly_m1_m7",
                "decision_support",
                "pipeline_end_to_end",
                "serialize_full",
                "serialize_compact",
                "serialize_summary",
                "gzip_full",
                "gzip_compact",
                "gzip_summary",
                "paginate_critical_events",
                "paginate_recommendations",
            ):
                self.assertIn(key, timings)
                self.assertEqual(timings[key]["unit"], "ms")
                self.assertEqual(timings[key]["count"], 1)

            sizes = entry["payload_bytes"]
            self.assertGreater(sizes["full_json_bytes"], sizes["summary_json_bytes"])
            self.assertGreater(sizes["compact_json_bytes"], sizes["summary_json_bytes"])
            self.assertLess(sizes["full_gzip_bytes"], sizes["full_json_bytes"])

    def test_in_process_mode_omits_peak_rss_explicitly(self) -> None:
        report = run_profiler([15], warmups=0, repeats=1, isolate_processes=False)
        self.assertFalse(report["isolated_worker_processes"])
        mem = report["results"][0]["memory"]
        self.assertEqual(mem["rss_scope"], "IN_PROCESS_SHARED")
        self.assertIsNone(mem["rss_worker_process_peak_working_set_mib"])
        self.assertIsNotNone(mem["rss_peak_unavailable_reason"])

    def test_worker_failure_timeout_and_malformed_output_fail_explicitly(self) -> None:
        # Non-zero exit code
        with patch("scientific.benchmarks.profiler.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="boom")
            with self.assertRaisesRegex(RuntimeError, "exit code 1"):
                _run_size_in_subprocess(10, warmups=0, repeats=1, timeout_seconds=5.0)

        # Timeout
        with patch("scientific.benchmarks.profiler.subprocess.run") as mock_run:
            mock_run.side_effect = subprocess.TimeoutExpired(cmd=[], timeout=5.0)
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                _run_size_in_subprocess(10, warmups=0, repeats=1, timeout_seconds=5.0)

        # Malformed JSON
        with patch("scientific.benchmarks.profiler.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="__GRIDPULSE_BENCH_WORKER_JSON__={bad json\n", stderr=""
            )
            with self.assertRaisesRegex(RuntimeError, "malformed JSON"):
                _run_size_in_subprocess(10, warmups=0, repeats=1, timeout_seconds=5.0)

        # Mismatched input_size
        with patch("scientific.benchmarks.profiler.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout='__GRIDPULSE_BENCH_WORKER_JSON__={"input_size": 99}\n', stderr=""
            )
            with self.assertRaisesRegex(RuntimeError, "mismatched input_size"):
                _run_size_in_subprocess(10, warmups=0, repeats=1, timeout_seconds=5.0)

    def test_cli_output_explicit_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "prof_v2.json")
            rc = profiler_main(["--sizes", "15", "--warmups", "0", "--repeats", "1", "--output", out_path])
            self.assertEqual(rc, 0)
            with open(out_path, encoding="utf-8") as fh:
                parsed = json.load(fh)
            self.assertEqual(parsed["schema_version"], BENCHMARK_SCHEMA_VERSION)
            self.assertEqual(parsed["results"][0]["input_size"], 15)


if __name__ == "__main__":
    unittest.main()
