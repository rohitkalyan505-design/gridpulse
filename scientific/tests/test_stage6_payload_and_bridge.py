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
