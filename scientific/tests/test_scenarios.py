"""
GridPulse — Stage 7C.1 Deterministic Synthetic Scenario Suite Tests
All fixtures are strictly SYNTHETIC. No wall-clock or network dependencies.
"""

from datetime import datetime, timezone
import json
import os
import tempfile
import unittest

from scientific.contracts.enums import (
    EvaluationStatus,
    EvidenceClassification,
    MeasurementQuality,
)
from scientific.pipeline.runner import run_scientific_pipeline
from scientific.scenarios import (
    SCENARIO_SCHEMA_VERSION,
    BehaviorClassification,
    ScenarioCategory,
    ScenarioExpectation,
    SyntheticScenario,
    evaluate_scenario,
    get_scenario,
    get_scenario_catalog,
    outcomes_to_json,
    run_scenarios,
)
from scientific.scenarios.generators import (
    DEFAULT_EXECUTION_TS,
    DEFAULT_START_TS,
    build_regular_batch,
    make_synthetic_asset_spec,
)
from scientific.scenarios.runner import main as runner_main


class TestSyntheticScenarioSuiteStage7C(unittest.TestCase):
    def test_catalog_schema_unique_ids_and_all_required_categories(self) -> None:
        catalog = get_scenario_catalog()
        self.assertGreaterEqual(len(catalog), 40)

        ids = [s.scenario_id for s in catalog]
        self.assertEqual(len(ids), len(set(ids)), "Duplicate scenario IDs detected.")

        cats = {s.category for s in catalog}
        for req in ScenarioCategory:
            self.assertIn(req, cats, f"Missing required scenario category: {req.value}")

        for sc in catalog:
            self.assertTrue(sc.is_synthetic)
            self.assertEqual(sc.start_timestamp.utcoffset(), timezone.utc.utcoffset(sc.start_timestamp))
            self.assertEqual(sc.execution_timestamp.utcoffset(), timezone.utc.utcoffset(sc.execution_timestamp))
            self.assertTrue(sc.known_limitations)
            self.assertTrue(sc.assumption_notes)

    def test_scenario_validation_rejects_non_utc_and_non_synthetic(self) -> None:
        naive = datetime(2026, 7, 1, 0, 0, 0)
        with self.assertRaises(ValueError):
            SyntheticScenario(
                scenario_id="BAD-UTC",
                name="Bad",
                description="Naive timestamp rejected",
                category=ScenarioCategory.NORMAL_OPERATION,
                asset_spec=None,
                nominal_interval_seconds=300.0,
                start_timestamp=naive,
                execution_timestamp=DEFAULT_EXECUTION_TS,
                sample_count=1,
                units_declared={"voltage_a": "V"},
                sensor_ids=(),
                build_input=lambda: (None, None),  # type: ignore[return-value]
                expectation=ScenarioExpectation(),
            )
        with self.assertRaises(ValueError):
            SyntheticScenario(
                scenario_id="BAD-SYNTH",
                name="Bad",
                description="Must remain synthetic",
                category=ScenarioCategory.NORMAL_OPERATION,
                asset_spec=None,
                nominal_interval_seconds=300.0,
                start_timestamp=DEFAULT_START_TS,
                execution_timestamp=DEFAULT_EXECUTION_TS,
                sample_count=1,
                units_declared={"voltage_a": "V"},
                sensor_ids=(),
                build_input=lambda: (None, None),  # type: ignore[return-value]
                expectation=ScenarioExpectation(),
                is_synthetic=False,
            )

    def test_jitter_requires_explicit_seed_and_is_reproducible(self) -> None:
        with self.assertRaises(ValueError):
            build_regular_batch(asset_id="TX-SEED", sample_count=5, voltage_jitter_v=0.5, seed=None)

        b1 = build_regular_batch(asset_id="TX-SEED", sample_count=8, voltage_jitter_v=0.5, seed=42)
        b2 = build_regular_batch(asset_id="TX-SEED", sample_count=8, voltage_jitter_v=0.5, seed=42)
        b3 = build_regular_batch(asset_id="TX-SEED", sample_count=8, voltage_jitter_v=0.5, seed=99)

        v1 = [r.readings[0].raw_value for r in b1.records]
        v2 = [r.readings[0].raw_value for r in b2.records]
        v3 = [r.readings[0].raw_value for r in b3.records]
        self.assertEqual(v1, v2)
        self.assertNotEqual(v1, v3)

    def test_all_registered_scenarios_pass_and_are_deterministic(self) -> None:
        outcomes_a = run_scenarios()
        outcomes_b = run_scenarios()
        self.assertEqual(len(outcomes_a), len(get_scenario_catalog()))

        for oa, ob in zip(outcomes_a, outcomes_b):
            self.assertTrue(oa.passed, f"Scenario {oa.scenario_id} failed: {[c.to_dict() for c in oa.checks if not c.passed]}")
            self.assertTrue(oa.is_synthetic)
            self.assertEqual(oa.scenario_id, ob.scenario_id)
            self.assertEqual(oa.run_id, ob.run_id)
            self.assertEqual(oa.config_digest, ob.config_digest)
            self.assertEqual(oa.telemetry_digest, ob.telemetry_digest)
            self.assertEqual(oa.recommendation_actions, ob.recommendation_actions)

    def test_scenario_isolation_no_shared_mutation(self) -> None:
        sc = get_scenario("SC-NORM-01")
        b1, cfg1 = sc.build_input()
        b2, cfg2 = sc.build_input()
        self.assertIsNot(b1, b2)
        self.assertIsNot(cfg1, cfg2)
        b1.records.clear()
        self.assertEqual(len(b2.records), 12)

    def test_json_output_and_cli_exit_codes(self) -> None:
        outcomes = run_scenarios(["SC-NORM-01", "SC-ANOM-05"])
        raw_json = outcomes_to_json(outcomes)
        parsed = json.loads(raw_json)
        self.assertEqual(parsed["schema_version"], SCENARIO_SCHEMA_VERSION)
        self.assertTrue(parsed["is_synthetic"])
        self.assertEqual(parsed["total"], 2)
        self.assertEqual(parsed["passed"], 2)
        self.assertEqual(parsed["failed"], 0)
        self.assertIn("NOT FIELD VALIDATION", parsed["disclaimer"])

        # Unknown scenario returns non-zero (2)
        rc_bad = runner_main(["--scenario", "SC-DOES-NOT-EXIST"])
        self.assertEqual(rc_bad, 2)

        # Valid explicit --output writes valid JSON without touching repo files
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "scenarios.json")
            rc_ok = runner_main(["--scenario", "SC-NORM-01", "--json", "--output", out_path])
            self.assertEqual(rc_ok, 0)
            with open(out_path, encoding="utf-8") as fh:
                written = json.load(fh)
            self.assertEqual(written["passed"], 1)

        # Failing expectation returns non-zero outcome
        def _build():
            aid = "TX-FAIL-TEST"
            spec = make_synthetic_asset_spec(aid)
            return build_regular_batch(asset_id=aid, sample_count=2), sc_cfg(spec)

        from scientific.pipeline.contracts import ScientificPipelineConfig

        def sc_cfg(spec):
            return ScientificPipelineConfig(execution_timestamp=DEFAULT_EXECUTION_TS, asset_spec=spec)

        failing_sc = SyntheticScenario(
            scenario_id="SC-TEST-FAIL",
            name="Intentional Failure Check",
            description="Confirms runner fails when expectation is unmet.",
            category=ScenarioCategory.NORMAL_OPERATION,
            asset_spec=make_synthetic_asset_spec("TX-FAIL-TEST"),
            nominal_interval_seconds=300.0,
            start_timestamp=DEFAULT_START_TS,
            execution_timestamp=DEFAULT_EXECUTION_TS,
            sample_count=2,
            units_declared={"voltage_a": "V"},
            sensor_ids=(),
            build_input=_build,
            expectation=ScenarioExpectation(
                expect_min_overload_cycles=1,  # intentionally impossible on nominal load
                behavior_classification=BehaviorClassification.DETERMINISTIC,
            ),
        )
        res_fail = evaluate_scenario(failing_sc)
        self.assertFalse(res_fail.passed)


if __name__ == "__main__":
    unittest.main()
