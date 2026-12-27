"""
GridPulse — Stage 6.2 & 6.5 Payload Optimization, Bridge, RSS & Large-Payload Tests
All fixtures are explicitly SYNTHETIC.
"""

from datetime import datetime, timezone
import json
import unittest

from scientific.api import ScientificServiceHandler
from scientific.benchmarks import read_process_rss
from scientific.benchmarks.benchmark_pipeline import make_synthetic_batch
from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import CoolingType, InsulationClass, WindingMaterial
from scientific.decisions.contracts import (
    DecisionPolicyConfig,
    OperationalContext,
    RecommendationActionType,
)
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline


def _base_api_body(**overrides):
    body = {
        "execution_timestamp": "2026-07-01T12:00:00Z",
        "tenant_id": "tenant-s6",
        "asset_spec": {
            "asset_id": "TX-S6-API",
            "rated_power_kva": 500.0,
            "primary_voltage_v": 11000.0,
            "secondary_voltage_v": 415.0,
            "rated_frequency_hz": 50.0,
            "phases": 3,
            "cooling_type": "ONAN",
            "winding_material": "COPPER",
            "insulation_class": "CLASS_A_105",
        },
        "telemetry": {
            "asset_id": "TX-S6-API",
            "nominal_interval_seconds": 300.0,
            "records": [
                {
                    "timestamp": "2026-07-01T10:00:00Z",
                    "asset_id": "TX-S6-API",
                    "readings": [
                        {"channel_tag": "voltage_a", "raw_value": 230.0, "source_unit": "V", "sensor_id": "MTR-V1"},
                        {"channel_tag": "current_a", "raw_value": 400.0, "source_unit": "A", "sensor_id": "CT-I1"},
                        {"channel_tag": "active_power", "raw_value": 90.0, "source_unit": "kW", "sensor_id": "MTR-P1"},
                    ],
                },
                {
                    "timestamp": "2026-07-01T10:05:00Z",
                    "asset_id": "TX-S6-API",
                    "readings": [
                        {"channel_tag": "voltage_a", "raw_value": 231.0, "source_unit": "V", "sensor_id": "MTR-V1"},
                        {"channel_tag": "current_a", "raw_value": 405.0, "source_unit": "A", "sensor_id": "CT-I1"},
                        {"channel_tag": "active_power", "raw_value": 92.0, "source_unit": "kW", "sensor_id": "MTR-P1"},
                    ],
                },
            ],
        },
        "enable_anomaly_detection": True,
    }
    body.update(overrides)
    return body


class TestStage6PayloadBridgeAndRss(unittest.TestCase):
    def setUp(self) -> None:
        self.secret = "synth-stage6-bridge-secret-0123456789"
        self.headers = {"X-GridPulse-Service-Key": self.secret}

    def test_summary_only_mode_preserves_identity_and_omits_records(self) -> None:
        spec = TransformerAssetSpec(
            asset_id="TX-BENCH-SYNTH",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=415.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
            operational_limits=OperationalLimits(max_continuous_loading_pu=1.0, emergency_loading_pu=1.3),
        )
        policy = DecisionPolicyConfig(
            policy_id="pol-s6",
            policy_version="1.0.0",
            policy_provenance="SYNTHETIC_TEST",
            enabled_actions=tuple(RecommendationActionType),
            min_persistence_seconds_for_engineering_review=300.0,
            min_corroborating_signals_for_inspection=2,
            min_corroborating_signals_for_maintenance_review=2,
            is_synthetic_preset=True,
        )
        cfg = ScientificPipelineConfig(
            execution_timestamp=datetime(2026, 2, 1, 0, 0, 0, tzinfo=timezone.utc),
            asset_spec=spec,
            decision_policy=policy,
            decision_operational_context=OperationalContext(
                asset_criticality="HIGH",
                criticality_source="synthetic_test",
                is_synthetic=True,
            ),
            decision_tenant_id="tenant-s6",
        )
        res = run_scientific_pipeline(make_synthetic_batch(1000), cfg)

        compact = res.to_compact_dict(include_records=True)
        summary = res.to_compact_dict(include_records=False)

        self.assertEqual(compact["mode"], "COMPACT_OPERATIONAL")
        self.assertTrue(compact["records_included"])
        self.assertEqual(len(compact["records"]), 1000)

        self.assertEqual(summary["mode"], "SUMMARY_ONLY")
        self.assertFalse(summary["records_included"])
        self.assertEqual(summary["records"], [])
        self.assertEqual(summary["record_count"], 1000)
        self.assertIn("per_record.timeseries_array", summary["omissions"])

        for key in (
            "run_id",
            "asset_id",
            "config_digest",
            "telemetry_digest",
            "stage_status",
            "validation_summary",
            "issue_counts",
            "critical_issues",
            "batch_loading",
        ):
            self.assertEqual(summary[key], compact[key])

        summary_bytes = len(json.dumps(summary, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        compact_bytes = len(json.dumps(compact, separators=(",", ":"), allow_nan=False).encode("utf-8"))
        self.assertLess(summary_bytes, 60_000)
        self.assertGreater(compact_bytes, summary_bytes * 10)

        with self.assertRaises(ValueError):
            res.to_compact_dict(include_records="false")  # type: ignore[arg-type]

    def test_bridge_include_records_and_configured_detectors(self) -> None:
        handler = ScientificServiceHandler(service_api_key=self.secret)

        # Strict bool check on include_records
        code, resp = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(include_records="false"),
        )
        self.assertEqual(code, 400)
        self.assertEqual(resp["error_code"], "VALIDATION_ERROR")

        # Summary-only over HTTP bridge
        code2, resp2 = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(include_records=False),
        )
        self.assertEqual(code2, 200)
        self.assertEqual(resp2["anomaly_scope"], "M5_TELEMETRY_INTEGRITY_ONLY")
        self.assertEqual(resp2["enabled_detectors"], ["M5_TELEMETRY_INTEGRITY"])
        self.assertEqual(resp2["result"]["mode"], "SUMMARY_ONLY")
        self.assertEqual(resp2["result"]["records"], [])
        self.assertEqual(resp2["result"]["record_count"], 2)

        # Configured subset with explicit M1 + M5
        code3, resp3 = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                include_records=False,
                anomaly_mode="configured_detectors",
                anomaly_config={
                    "enable_m1_excursions": True,
                    "m1_config": {"min_persistence_duration_seconds": 300.0, "min_consecutive_samples": 1},
                    "enable_m5_telemetry_integrity": True,
                },
            ),
        )
        self.assertEqual(code3, 200)
        self.assertEqual(resp3["anomaly_scope"], "CONFIGURED_SUBSET")
        self.assertEqual(resp3["enabled_detectors"], ["M1_EXCURSIONS", "M5_TELEMETRY_INTEGRITY"])

        # Empty detectors rejected
        code4, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(anomaly_mode="configured_detectors", anomaly_config={}),
        )
        self.assertEqual(code4, 400)

        # Unknown key rejected
        code5, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m5_telemetry_integrity": True, "bogus_key": 1},
            ),
        )
        self.assertEqual(code5, 400)

        # Non-dict m5_config rejected strictly (never silently defaulted)
        code6, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m5_telemetry_integrity": True, "m5_config": "invalid"},
            ),
        )
        self.assertEqual(code6, 400)

        # M-03: m5_integrity_only rejects non-null anomaly_config (empty dict or populated dict)
        for bad_cfg in ({}, {"enable_m1_excursions": True}):
            code_conflict, resp_conflict = handler.handle_run_pipeline(
                headers=self.headers,
                body=_base_api_body(
                    anomaly_mode="m5_integrity_only",
                    anomaly_config=bad_cfg,
                ),
            )
            self.assertEqual(code_conflict, 400)
            self.assertEqual(resp_conflict["error_code"], "VALIDATION_ERROR")

        # Null or omitted anomaly_config in m5_integrity_only stays backward-compatible (200)
        code_null, resp_null = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(anomaly_mode="m5_integrity_only", anomaly_config=None),
        )
        self.assertEqual(code_null, 200)
        self.assertEqual(resp_null["anomaly_scope"], "M5_TELEMETRY_INTEGRITY_ONLY")
        self.assertEqual(resp_null["enabled_detectors"], ["M5_TELEMETRY_INTEGRITY"])

    def test_m6_baseline_bridge_parity_and_validation(self) -> None:
        handler = ScientificServiceHandler(service_api_key=self.secret)
        valid_baseline = {
            "baseline_id": "base-s7b-01",
            "asset_id": "TX-S6-API",
            "feature_names": ["v_a_rms"],
            "baseline_window_start": "2026-06-01T00:00:00Z",
            "baseline_window_end": "2026-06-30T23:55:00Z",
            "min_baseline_samples": 10,
            "source_class": "ASSET_VERIFIED",
            "is_verified": True,
            "feature_stats": {
                "v_a_rms": {
                    "feature_name": "v_a_rms",
                    "unit": "V",
                    "median": 220.0,
                    "mad": 1.0,
                    "sample_count": 100,
                    "evidence": "INFERRED",
                }
            },
        }
        valid_m6 = {
            "feature_thresholds_mad_z": {"v_a_rms": 3.5},
            "min_baseline_samples": 10,
            "min_consecutive_samples": 1,
        }

        # Valid M6 runs actual M6_BASELINE_MAD detector (230V vs median=220, MAD=1 -> z=6.74 > 3.5)
        code, resp = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                include_records=False,
                anomaly_mode="configured_detectors",
                anomaly_config={
                    "enable_m6_baseline": True,
                    "m6_config": valid_m6,
                },
                anomaly_baseline_spec=valid_baseline,
            ),
        )
        self.assertEqual(code, 200)
        self.assertEqual(resp["anomaly_scope"], "CONFIGURED_SUBSET")
        self.assertEqual(resp["enabled_detectors"], ["M6_BASELINE_MAD"])
        m6_status = resp["result"]["anomaly_assessment"]["detector_statuses"]["M6_BASELINE_MAD"]
        self.assertEqual(m6_status["status"], "EVALUATED")
        self.assertGreaterEqual(m6_status["event_count"], 1)

        # Missing baseline -> 400
        code_nobase, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
            ),
        )
        self.assertEqual(code_nobase, 400)

        # Missing m6_config -> 400
        code_nocfg, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True},
                anomaly_baseline_spec=valid_baseline,
            ),
        )
        self.assertEqual(code_nocfg, 400)

        # Baseline supplied when M6 disabled -> 400 (no silent config loss)
        code_disabled_base, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m5_telemetry_integrity": True, "enable_m6_baseline": False},
                anomaly_baseline_spec=valid_baseline,
            ),
        )
        self.assertEqual(code_disabled_base, 400)

        # Baseline supplied in m5_integrity_only -> 400
        code_m5_base, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="m5_integrity_only",
                anomaly_baseline_spec=valid_baseline,
            ),
        )
        self.assertEqual(code_m5_base, 400)

        # Baseline supplied when anomaly detection disabled -> 400
        code_off_base, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                enable_anomaly_detection=False,
                anomaly_baseline_spec=valid_baseline,
            ),
        )
        self.assertEqual(code_off_base, 400)

        # Asset ID mismatch -> 400
        mismatch_base = {**valid_baseline, "asset_id": "TX-WRONG-ASSET"}
        code_mm, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                anomaly_baseline_spec=mismatch_base,
            ),
        )
        self.assertEqual(code_mm, 400)

        # Boolean numeric / NaN / Infinity / evidence=UNKNOWN -> 400
        for bad_stats in (
            {**valid_baseline["feature_stats"]["v_a_rms"], "median": True},
            {**valid_baseline["feature_stats"]["v_a_rms"], "mad": float("nan")},
            {**valid_baseline["feature_stats"]["v_a_rms"], "mad": float("inf")},
            {**valid_baseline["feature_stats"]["v_a_rms"], "evidence": "UNKNOWN"},
        ):
            bad_b = {**valid_baseline, "feature_stats": {"v_a_rms": bad_stats}}
            c_bad, _ = handler.handle_run_pipeline(
                headers=self.headers,
                body=_base_api_body(
                    anomaly_mode="configured_detectors",
                    anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                    anomaly_baseline_spec=bad_b,
                ),
            )
            self.assertEqual(c_bad, 400)

        # Bool / invalid threshold in m6_config -> 400
        for bad_thr in (True, 0, -1.0, float("nan")):
            c_thr, _ = handler.handle_run_pipeline(
                headers=self.headers,
                body=_base_api_body(
                    anomaly_mode="configured_detectors",
                    anomaly_config={
                        "enable_m6_baseline": True,
                        "m6_config": {**valid_m6, "feature_thresholds_mad_z": {"v_a_rms": bad_thr}},
                    },
                    anomaly_baseline_spec=valid_baseline,
                ),
            )
            self.assertEqual(c_thr, 400)

        # Stage 7B.2 (M-3): Recursive strict validation of model_metadata
        # Non-finite floats, unsupported objects, non-string keys, and circular references -> 400
        circular_dict = {}
        circular_dict["self"] = circular_dict
        circular_list = []
        circular_list.append(circular_list)

        bad_metadata_cases = (
            {"bad": float("nan")},
            {"bad": float("inf")},
            {"bad": float("-inf")},
            {"nested": {"deep": {"nan": float("nan")}}},
            {"nested": {"deep": {"inf": float("inf")}}},
            {"nested": {"deep": {"ninf": float("-inf")}}},
            {"items": [1, {"x": float("nan")}]},
            {"items": [1, [2, float("inf")]]},
            {"items": [float("-inf")]},
            {"obj": object()},
            {"dt": datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc)},
            {"tup": (1, 2)},
            {1: "non-string-top-key"},
            {"nested": {1: "non-string-nested-key"}},
            circular_dict,
            {"nested": circular_list},
            "not-an-object",
            None,
        )
        for bad_meta in bad_metadata_cases:
            bad_b = {**valid_baseline, "model_metadata": bad_meta}
            c_meta, r_meta = handler.handle_run_pipeline(
                headers=self.headers,
                body=_base_api_body(
                    anomaly_mode="configured_detectors",
                    anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                    anomaly_baseline_spec=bad_b,
                ),
            )
            self.assertEqual(c_meta, 400, f"Expected 400 for model_metadata={bad_meta!r}")
            self.assertEqual(r_meta["error_code"], "VALIDATION_ERROR")

        # Valid finite nested metadata executes M6 cleanly (including shared non-circular ref)
        shared_leaf = {"window_days": 30, "tags": ["synthetic", "on-peak"], "gain": 1.0, "note": None, "ok": True}
        valid_meta_base = {
            **valid_baseline,
            "model_metadata": {
                "source": "synthetic-fit",
                "primary": shared_leaf,
                "mirror": shared_leaf,
                "nested_list": [1, 2.5, {"label": "baseline"}],
            },
        }
        c_meta_ok, r_meta_ok = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                include_records=False,
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                anomaly_baseline_spec=valid_meta_base,
            ),
        )
        self.assertEqual(c_meta_ok, 200)
        m6_ok_status = r_meta_ok["result"]["anomaly_assessment"]["detector_statuses"]["M6_BASELINE_MAD"]
        self.assertEqual(m6_ok_status["status"], "EVALUATED")
        self.assertGreaterEqual(m6_ok_status["event_count"], 1)

        # Additional M6 edge cases: non-UTC window, MAD==0 without floor, unit mismatch,
        # min_value > max_value, bool/non-finite mad_floor_by_feature
        non_utc_base = {**valid_baseline, "baseline_window_start": "2026-06-01T00:00:00+05:30"}
        c_nu, r_nu = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                anomaly_baseline_spec=non_utc_base,
            ),
        )
        self.assertEqual(c_nu, 400)
        self.assertEqual(r_nu["error_code"], "VALIDATION_ERROR")

        min_gt_max_base = {
            **valid_baseline,
            "feature_stats": {
                "v_a_rms": {**valid_baseline["feature_stats"]["v_a_rms"], "min_value": 250.0, "max_value": 200.0}
            },
        }
        c_mmv, r_mmv = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                anomaly_baseline_spec=min_gt_max_base,
            ),
        )
        self.assertEqual(c_mmv, 400)
        self.assertEqual(r_mmv["error_code"], "VALIDATION_ERROR")

        for bad_floor in (True, float("nan"), float("inf"), -0.5):
            c_fl, r_fl = handler.handle_run_pipeline(
                headers=self.headers,
                body=_base_api_body(
                    anomaly_mode="configured_detectors",
                    anomaly_config={
                        "enable_m6_baseline": True,
                        "m6_config": {**valid_m6, "mad_floor_by_feature": {"v_a_rms": bad_floor}},
                    },
                    anomaly_baseline_spec=valid_baseline,
                ),
            )
            self.assertEqual(c_fl, 400)
            self.assertEqual(r_fl["error_code"], "VALIDATION_ERROR")

        # MAD == 0 without floor -> safe INSUFFICIENT_EVIDENCE, 0 events
        mad_zero_base = {
            **valid_baseline,
            "feature_stats": {
                "v_a_rms": {**valid_baseline["feature_stats"]["v_a_rms"], "mad": 0.0}
            },
        }
        c_mz, r_mz = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                include_records=False,
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                anomaly_baseline_spec=mad_zero_base,
            ),
        )
        self.assertEqual(c_mz, 200)
        mz_st = r_mz["result"]["anomaly_assessment"]["detector_statuses"]["M6_BASELINE_MAD"]
        self.assertEqual(mz_st["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(mz_st["event_count"], 0)

        # Unit mismatch (A vs V) -> safe INSUFFICIENT_EVIDENCE, 0 events
        unit_mm_base = {
            **valid_baseline,
            "feature_stats": {
                "v_a_rms": {**valid_baseline["feature_stats"]["v_a_rms"], "unit": "A"}
            },
        }
        c_um, r_um = handler.handle_run_pipeline(
            headers=self.headers,
            body=_base_api_body(
                include_records=False,
                anomaly_mode="configured_detectors",
                anomaly_config={"enable_m6_baseline": True, "m6_config": valid_m6},
                anomaly_baseline_spec=unit_mm_base,
            ),
        )
        self.assertEqual(c_um, 200)
        um_st = r_um["result"]["anomaly_assessment"]["detector_statuses"]["M6_BASELINE_MAD"]
        self.assertEqual(um_st["status"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(um_st["event_count"], 0)

    def test_rss_helper_reports_positive_or_unavailable_never_fake_zero(self) -> None:
        snap = read_process_rss()
        if snap.available:
            assert snap.working_set_mb is not None
            self.assertGreater(snap.working_set_mb, 0.0)
            if snap.peak_working_set_mb is not None:
                self.assertGreater(snap.peak_working_set_mb, 0.0)
        else:
            self.assertIsNone(snap.working_set_mb)
            self.assertIsNotNone(snap.reason)


if __name__ == "__main__":
    unittest.main()
