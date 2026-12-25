"""
GridPulse — Phase 2 Step 2 Data Validation & Ingestion Unit Tests
Tests all 20 required behaviors and the five approved corrections.
"""

from datetime import datetime, timedelta, timezone
import math
import unittest

from scientific.contracts.asset import (
    CoolingType,
    InsulationClass,
    OperationalLimits,
    TransformerAssetSpec,
    WindingMaterial,
)
from scientific.contracts.enums import (
    EvidenceClassification,
    IssueSeverity,
    MeasurementQuality,
)
from scientific.contracts.issues import (
    PhysicalBoundaryError,
    ProcessingIssue,
    TelemetryValidationError,
)
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.ingestion.parser import (
    parse_raw_telemetry_batch,
    parse_raw_telemetry_batch_with_issues,
)
from scientific.validation.engine import TelemetryValidator
from scientific.validation.rules import (
    FlatlineThreshold,
    GenericSanityLimits,
    MeasurementType,
    ValidationConfig,
)


class TestDataValidationRules(unittest.TestCase):
    """Test suite covering the full Step 2 Data Validation pipeline."""

    def setUp(self):
        self.asset_id = "TX-SUB01-DT04"
        self.asset_spec = TransformerAssetSpec(
            asset_id=self.asset_id,
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=433.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
            operational_limits=OperationalLimits(
                voltage_tolerance_lower_pu=0.90,
                voltage_tolerance_upper_pu=1.10,
            ),
        )
        self.validator = TelemetryValidator(asset_spec=self.asset_spec)
        self.strict_validator = TelemetryValidator(
            config=ValidationConfig(strict_mode=True),
            asset_spec=self.asset_spec,
        )

    def _make_sample_record(
        self,
        ts: datetime,
        v_a: float = 240.0,
        v_b: float = 240.0,
        v_c: float = 240.0,
        i_a: float = 50.0,
        i_b: float = 50.0,
        i_c: float = 50.0,
        freq: float = 50.0,
        pf: float = 0.95,
        t_amb: float = 25.0,
    ) -> RawTelemetryRecord:
        """Helper to create a standard valid three-phase raw record."""
        return RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[
                RawTelemetryReading(channel_tag="voltage_a", raw_value=v_a, source_unit="V", timestamp=ts),
                RawTelemetryReading(channel_tag="voltage_b", raw_value=v_b, source_unit="V", timestamp=ts),
                RawTelemetryReading(channel_tag="voltage_c", raw_value=v_c, source_unit="V", timestamp=ts),
                RawTelemetryReading(channel_tag="current_a", raw_value=i_a, source_unit="A", timestamp=ts),
                RawTelemetryReading(channel_tag="current_b", raw_value=i_b, source_unit="A", timestamp=ts),
                RawTelemetryReading(channel_tag="current_c", raw_value=i_c, source_unit="A", timestamp=ts),
                RawTelemetryReading(channel_tag="frequency", raw_value=freq, source_unit="Hz", timestamp=ts),
                RawTelemetryReading(channel_tag="power_factor", raw_value=pf, source_unit="ratio", timestamp=ts),
                RawTelemetryReading(channel_tag="ambient_temp", raw_value=t_amb, source_unit="degC", timestamp=ts),
            ],
        )

    # -------------------------------------------------------------------------
    # Test 1: Valid Telemetry Accepted
    # -------------------------------------------------------------------------
    def test_01_valid_telemetry_accepted(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = self._make_sample_record(ts)
        batch = RawTelemetryBatch(
            asset_id=self.asset_id,
            nominal_interval_seconds=60,
            records=[record],
        )
        val_batch, issues = self.validator.validate_batch(batch)

        self.assertEqual(val_batch.validation_summary.valid_records, 1)
        self.assertEqual(val_batch.validation_summary.bad_records, 0)
        self.assertEqual(len(val_batch.records), 1)
        rec = val_batch.records[0]
        self.assertEqual(rec.voltage_a.quality, MeasurementQuality.GOOD)
        self.assertEqual(rec.voltage_a.evidence, EvidenceClassification.MEASURED)
        self.assertEqual(rec.voltage_a.value, 240.0)
        self.assertEqual(rec.frequency.quality, MeasurementQuality.GOOD)
        self.assertEqual(rec.frequency.value, 50.0)

    # -------------------------------------------------------------------------
    # Test 2: Missing Asset ID Rejected
    # -------------------------------------------------------------------------
    def test_02_missing_asset_id_rejected(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        # In parser
        with self.assertRaises(TelemetryValidationError) as ctx:
            parse_raw_telemetry_batch({"nominal_interval_seconds": 60, "records": []}, strict=True)
        self.assertIn("asset_id", str(ctx.exception))

        # In validator strict mode
        with self.assertRaises(ValueError):
            RawTelemetryBatch(asset_id="", nominal_interval_seconds=60, records=[])

    # -------------------------------------------------------------------------
    # Test 3: Missing Measurement Identifier Handled
    # -------------------------------------------------------------------------
    def test_03_missing_measurement_identifier(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        # Empty channel tag rejected in reading post_init
        with self.assertRaises(ValueError):
            RawTelemetryReading(channel_tag="", raw_value=230.0, source_unit="V", timestamp=ts)

        # In parser with missing channel_tag in strict mode
        payload = {
            "asset_id": self.asset_id,
            "records": [{"timestamp": ts.isoformat(), "readings": [{"raw_value": 230.0, "source_unit": "V"}]}],
        }
        with self.assertRaises(TelemetryValidationError):
            parse_raw_telemetry_batch(payload, strict=True)

    # -------------------------------------------------------------------------
    # Test 4: Missing Timestamp Rejected
    # -------------------------------------------------------------------------
    def test_04_missing_timestamp_rejected(self):
        payload = {
            "asset_id": self.asset_id,
            "records": [{"readings": [{"channel_tag": "va", "raw_value": 230.0, "source_unit": "V"}]}],
        }
        with self.assertRaises(TelemetryValidationError) as ctx:
            parse_raw_telemetry_batch(payload, strict=True)
        self.assertIn("timestamp", str(ctx.exception))

    # -------------------------------------------------------------------------
    # Test 5: Timezone-Naive Timestamp Rejected
    # -------------------------------------------------------------------------
    def test_05_timezone_naive_timestamp_rejected(self):
        naive_str = "2026-09-23T12:00:00"  # No UTC offset or Z
        payload = {
            "asset_id": self.asset_id,
            "records": [{"timestamp": naive_str, "readings": [{"channel_tag": "va", "raw_value": 230.0, "source_unit": "V"}]}],
        }
        with self.assertRaises(TelemetryValidationError) as ctx:
            parse_raw_telemetry_batch(payload, strict=True)
        self.assertIn("timezone-naive", str(ctx.exception))

    # -------------------------------------------------------------------------
    # Test 6: Malformed Timestamp Rejected
    # -------------------------------------------------------------------------
    def test_06_malformed_timestamp_rejected(self):
        payload = {
            "asset_id": self.asset_id,
            "records": [{"timestamp": "not-a-timestamp", "readings": []}],
        }
        with self.assertRaises(TelemetryValidationError):
            parse_raw_telemetry_batch(payload, strict=True)

    # -------------------------------------------------------------------------
    # Test 7: Unsupported Unit Rejected
    # -------------------------------------------------------------------------
    def test_07_unsupported_unit_rejected(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=230.0, source_unit="psi", timestamp=ts)],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])

        # In strict mode: raises exception
        with self.assertRaises(TelemetryValidationError) as ctx:
            self.strict_validator.validate_batch(batch)
        self.assertIn("allowed engineering unit", str(ctx.exception))

        # In fault-tolerant mode: flagged as BAD quality
        val_batch, issues = self.validator.validate_batch(batch)
        self.assertEqual(val_batch.records[0].voltage_a.quality, MeasurementQuality.BAD)
        self.assertTrue(any(i.code == "ERR_UNSUPPORTED_UNIT" for i in issues))

    # -------------------------------------------------------------------------
    # Test 8: Invalid Numeric Value Detected
    # -------------------------------------------------------------------------
    def test_08_invalid_numeric_value_detected(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=float("nan"), source_unit="V", timestamp=ts)],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])

        val_batch, issues = self.validator.validate_batch(batch)
        self.assertEqual(val_batch.records[0].voltage_a.quality, MeasurementQuality.BAD)
        self.assertIsNone(val_batch.records[0].voltage_a.value)
        self.assertTrue(any(i.code == "ERR_INVALID_NUMERIC" for i in issues))

    # -------------------------------------------------------------------------
    # Test 9: Missing Telemetry Represented Correctly
    # -------------------------------------------------------------------------
    def test_09_missing_telemetry_representation(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        # Omit current_b completely from record
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[
                RawTelemetryReading(channel_tag="voltage_a", raw_value=240.0, source_unit="V", timestamp=ts),
                RawTelemetryReading(channel_tag="current_a", raw_value=50.0, source_unit="A", timestamp=ts),
                RawTelemetryReading(channel_tag="current_b", raw_value=None, source_unit="A", timestamp=ts),  # Explicit None
            ],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        val_batch, _ = self.validator.validate_batch(batch)

        rec = val_batch.records[0]
        # Missing current_b must be None, MISSING, UNKNOWN
        self.assertIsNone(rec.current_b.value)
        self.assertEqual(rec.current_b.quality, MeasurementQuality.MISSING)
        self.assertEqual(rec.current_b.evidence, EvidenceClassification.UNKNOWN)

        # Omitted voltage_c must also be None, MISSING, UNKNOWN
        self.assertIsNone(rec.voltage_c.value)
        self.assertEqual(rec.voltage_c.quality, MeasurementQuality.MISSING)
        self.assertEqual(rec.voltage_c.evidence, EvidenceClassification.UNKNOWN)

    # -------------------------------------------------------------------------
    # Test 10: Duplicate Identical Record Detected & Provenance Preserved
    # -------------------------------------------------------------------------
    def test_10_duplicate_identical_record_detected(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[
                RawTelemetryReading(channel_tag="voltage_a", raw_value=240.0, source_unit="V", timestamp=ts),
                RawTelemetryReading(channel_tag="voltage_a", raw_value=240.0, source_unit="V", timestamp=ts),  # Duplicate identical
            ],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        val_batch, issues = self.validator.validate_batch(batch)

        rec = val_batch.records[0]
        self.assertEqual(rec.voltage_a.value, 240.0)
        self.assertEqual(rec.voltage_a.quality, MeasurementQuality.GOOD)
        # Provenance trace must be recorded
        self.assertTrue(any(i.code == "INFO_DUPLICATE_IDENTICAL" for i in issues))

    # -------------------------------------------------------------------------
    # Test 11: Conflicting Duplicate Detected and Flagged SUSPECT
    # -------------------------------------------------------------------------
    def test_11_duplicate_conflicting_detected(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[
                RawTelemetryReading(channel_tag="voltage_a", raw_value=240.0, source_unit="V", timestamp=ts),
                RawTelemetryReading(channel_tag="voltage_a", raw_value=210.0, source_unit="V", timestamp=ts),  # Conflicting!
            ],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        val_batch, issues = self.validator.validate_batch(batch)

        rec = val_batch.records[0]
        # Conflicting duplicate must NOT silently become clean telemetry
        self.assertEqual(rec.voltage_a.quality, MeasurementQuality.SUSPECT)
        self.assertTrue(any(i.code == "WARN_DUPLICATE_CONFLICTING" for i in issues))

    # -------------------------------------------------------------------------
    # Test 12: Flatline Detection Works Deterministically Across Sequence
    # -------------------------------------------------------------------------
    def test_12_flatline_detection_deterministic(self):
        records = []
        for i in range(6):  # 6 consecutive intervals (>= 5 threshold)
            ts = datetime(2026, 9, 23, 12, i, 0, tzinfo=timezone.utc)
            # voltage_a remains identical at 235.0 V
            records.append(
                RawTelemetryRecord(
                    asset_id=self.asset_id,
                    timestamp=ts,
                    readings=[
                        RawTelemetryReading(channel_tag="voltage_a", raw_value=235.0, source_unit="V", timestamp=ts),
                        RawTelemetryReading(channel_tag="voltage_b", raw_value=230.0 + i * 0.5, source_unit="V", timestamp=ts),  # Varying
                    ],
                )
            )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=records)
        val_batch, issues = self.validator.validate_batch(batch)

        # 5th and 6th records should be flagged as SUSPECT for voltage_a
        self.assertEqual(val_batch.records[0].voltage_a.quality, MeasurementQuality.GOOD)
        self.assertEqual(val_batch.records[4].voltage_a.quality, MeasurementQuality.SUSPECT)
        self.assertEqual(val_batch.records[5].voltage_a.quality, MeasurementQuality.SUSPECT)

        # voltage_b varied and must remain GOOD
        self.assertEqual(val_batch.records[5].voltage_b.quality, MeasurementQuality.GOOD)
        self.assertTrue(any(i.code == "WARN_FLATLINE_DETECTED" for i in issues))

    # -------------------------------------------------------------------------
    # Test 13: Flatline Does NOT Claim Sensor Failure or Asset Abnormality
    # -------------------------------------------------------------------------
    def test_13_flatline_does_not_claim_sensor_failure(self):
        records = [
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=datetime(2026, 9, 23, 12, i, 0, tzinfo=timezone.utc),
                readings=[RawTelemetryReading(channel_tag="frequency", raw_value=50.000, source_unit="Hz", timestamp=datetime(2026, 9, 23, 12, i, 0, tzinfo=timezone.utc))],
            )
            for i in range(6)
        ]
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=records)
        _, issues = self.validator.validate_batch(batch)

        flatline_issues = [i for i in issues if i.code == "WARN_FLATLINE_DETECTED"]
        self.assertTrue(len(flatline_issues) > 0)
        for issue in flatline_issues:
            self.assertIn("does not assert sensor failure or asset abnormality", issue.message)
            self.assertNotIn("sensor failure", issue.message.lower().replace("does not assert sensor failure", ""))
            self.assertNotIn("sensor malfunction", issue.message.lower())

    # -------------------------------------------------------------------------
    # Test 14: Range Validation Enforces Generic Sanity Conventions
    # -------------------------------------------------------------------------
    def test_14_range_validation_sanity_limits(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        # Negative frequency and extreme voltage
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[
                RawTelemetryReading(channel_tag="frequency", raw_value=-10.0, source_unit="Hz", timestamp=ts),
                RawTelemetryReading(channel_tag="voltage_a", raw_value=250000.0, source_unit="V", timestamp=ts),  # > 100 kV sanity
            ],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])

        val_batch, issues = self.validator.validate_batch(batch)
        self.assertIn(val_batch.records[0].frequency.quality, (MeasurementQuality.OUT_OF_RANGE, MeasurementQuality.BAD))
        self.assertEqual(val_batch.records[0].voltage_a.quality, MeasurementQuality.OUT_OF_RANGE)
        self.assertTrue(any(i.code == "ERR_SANITY_LIMIT_EXCEEDED" for i in issues))

    # -------------------------------------------------------------------------
    # Test 15: Asset-Specific Limits Distinguishable from Generic Sanity Limits
    # -------------------------------------------------------------------------
    def test_15_asset_specific_limits_distinguishable(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        # Nominal line-to-neutral is 433 / sqrt(3) ~= 250 V.
        # Upper limit is 250 * 1.10 = 275 V.
        # 300 V is physically plausible (< 100 kV generic sanity), but exceeds asset operating limit.
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=300.0, source_unit="V", timestamp=ts)],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        val_batch, issues = self.validator.validate_batch(batch)

        rec = val_batch.records[0]
        # Telemetry quality must remain GOOD because the measurement is physically plausible!
        self.assertEqual(rec.voltage_a.quality, MeasurementQuality.GOOD)
        self.assertEqual(rec.voltage_a.value, 300.0)

        # Operational finding must be separately logged without marking telemetry BAD
        op_issues = [i for i in issues if i.code == "OPERATIONAL_LIMIT_VOLTAGE_EXCURSION"]
        self.assertEqual(len(op_issues), 1)
        self.assertEqual(op_issues[0].severity, IssueSeverity.WARNING)
        self.assertIn("exceeds configured asset operational envelope", op_issues[0].message)

    # -------------------------------------------------------------------------
    # Test 16: Invalid Records Cannot Silently Become Valid Records
    # -------------------------------------------------------------------------
    def test_16_invalid_records_cannot_silently_become_valid(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=-50.0, source_unit="V", timestamp=ts)],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        val_batch, _ = self.validator.validate_batch(batch)

        # Cannot silently be GOOD or 0.0
        self.assertNotEqual(val_batch.records[0].voltage_a.quality, MeasurementQuality.GOOD)
        self.assertIsNone(val_batch.records[0].voltage_a.value)

    # -------------------------------------------------------------------------
    # Test 17: Fault-Tolerant Mode Isolates Invalid Records Without Crashing
    # -------------------------------------------------------------------------
    def test_17_fault_tolerant_mode_isolates_without_crashing(self):
        ts1 = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        ts2 = datetime(2026, 9, 23, 12, 1, 0, tzinfo=timezone.utc)
        records = [
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=ts1,
                readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=240.0, source_unit="V", timestamp=ts1)],
            ),
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=ts2,
                readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=-999.0, source_unit="V", timestamp=ts2)],  # Bad
            ),
        ]
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=records)

        # Fault-tolerant mode (default) must not raise an exception
        val_batch, issues = self.validator.validate_batch(batch)
        self.assertEqual(len(val_batch.records), 2)
        self.assertEqual(val_batch.records[0].voltage_a.quality, MeasurementQuality.GOOD)
        self.assertEqual(val_batch.records[1].voltage_a.quality, MeasurementQuality.BAD)

    # -------------------------------------------------------------------------
    # Test 18: Strict Mode Follows Defined Contract (Raises Exceptions)
    # -------------------------------------------------------------------------
    def test_18_strict_mode_raises_exceptions(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="frequency", raw_value=-5.0, source_unit="Hz", timestamp=ts)],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])

        with self.assertRaises(PhysicalBoundaryError):
            self.strict_validator.validate_batch(batch)

    # -------------------------------------------------------------------------
    # Test 19: ProcessingIssue Records Contain Useful Diagnostics
    # -------------------------------------------------------------------------
    def test_19_processing_issue_diagnostics(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=250000.0, source_unit="V", timestamp=ts)],
        )
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        _, issues = self.validator.validate_batch(batch)

        issue = issues[0]
        self.assertEqual(issue.stage, "validation")
        self.assertEqual(issue.code, "ERR_SANITY_LIMIT_EXCEEDED")
        self.assertEqual(issue.severity, IssueSeverity.CRITICAL)
        self.assertIsNotNone(issue.timestamp)
        self.assertEqual(issue.field_name, "VOLTAGE_A")
        self.assertIn("GridPulse data-quality sanity convention", issue.message)

    # -------------------------------------------------------------------------
    # Test 20: Validated Telemetry Serialization is Deterministic
    # -------------------------------------------------------------------------
    def test_20_serialization_deterministic(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)
        record = self._make_sample_record(ts)
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[record])
        val_batch, _ = self.validator.validate_batch(batch)

        rec = val_batch.records[0]
        # Verify attributes exist and serialize cleanly
        self.assertEqual(rec.asset_id, self.asset_id)
        self.assertEqual(rec.timestamp.isoformat(), "2026-09-23T12:00:00+00:00")
        self.assertEqual(rec.voltage_a.quality.value, "GOOD")
        self.assertEqual(rec.voltage_a.evidence.value, "MEASURED")

    # -------------------------------------------------------------------------
    # Test 21: Power Factor Validation Domain [-1.0, 1.0] (Correction #2)
    # -------------------------------------------------------------------------
    def test_21_power_factor_validation_domain(self):
        ts = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc)

        # Valid power factor: 0.95
        rec_valid = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="power_factor", raw_value=0.95, source_unit="ratio", timestamp=ts)],
        )
        batch_valid = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[rec_valid])
        val_valid, _ = self.validator.validate_batch(batch_valid)
        self.assertEqual(val_valid.records[0].power_factor.quality, MeasurementQuality.GOOD)
        self.assertEqual(val_valid.records[0].power_factor.value, 0.95)

        # Negative power factor (leading): -0.85 (valid in IEEE convention)
        rec_neg = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="power_factor", raw_value=-0.85, source_unit="ratio", timestamp=ts)],
        )
        batch_neg = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[rec_neg])
        val_neg, _ = self.validator.validate_batch(batch_neg)
        self.assertEqual(val_neg.records[0].power_factor.quality, MeasurementQuality.GOOD)
        self.assertEqual(val_neg.records[0].power_factor.value, -0.85)

        # Invalid power factor: 1.25 (|PF| > 1.0)
        rec_inv = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=ts,
            readings=[RawTelemetryReading(channel_tag="power_factor", raw_value=1.25, source_unit="ratio", timestamp=ts)],
        )
        batch_inv = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=[rec_inv])
        val_inv, issues = self.validator.validate_batch(batch_inv)
        self.assertEqual(val_inv.records[0].power_factor.quality, MeasurementQuality.BAD)
        self.assertTrue(any(i.code == "ERR_POWER_FACTOR_OUT_OF_BOUNDS" for i in issues))

    # -------------------------------------------------------------------------
    # Test 22: Flatline Configurable Tolerances (Correction #3)
    # -------------------------------------------------------------------------
    def test_22_flatline_configurable_tolerances(self):
        # Configure voltage flatline threshold to abs_tol=0.5 V
        custom_config = ValidationConfig(
            flatline_thresholds={
                MeasurementType.VOLTAGE_A: FlatlineThreshold(min_consecutive_readings=3, abs_tol=0.5),
            }
        )
        custom_validator = TelemetryValidator(config=custom_config, asset_spec=self.asset_spec)

        records = [
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=datetime(2026, 9, 23, 12, i, 0, tzinfo=timezone.utc),
                readings=[RawTelemetryReading(channel_tag="voltage_a", raw_value=230.0 + (i * 0.2), source_unit="V", timestamp=datetime(2026, 9, 23, 12, i, 0, tzinfo=timezone.utc))],
            )
            for i in range(4)
        ]
        # Intervals 0->1 delta=0.2 (< 0.5), 1->2 delta=0.2 (< 0.5) => 3 consecutive within abs_tol=0.5
        batch = RawTelemetryBatch(asset_id=self.asset_id, nominal_interval_seconds=60, records=records)
        val_batch, issues = custom_validator.validate_batch(batch)

        self.assertEqual(val_batch.records[2].voltage_a.quality, MeasurementQuality.SUSPECT)
        self.assertTrue(any(i.code == "WARN_FLATLINE_DETECTED" for i in issues))


class TestStage2ValidationHardening(unittest.TestCase):
    """Stage 2 regression tests covering S-02 (units), S-03 (voltage semantics), and S-04 (data quality)."""

    def setUp(self):
        self.asset_id = "TX-STAGE2-001"
        self.asset_spec = TransformerAssetSpec(
            asset_id=self.asset_id,
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=433.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
        )
        self.validator = TelemetryValidator(asset_spec=self.asset_spec)
        self.ts = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)

    # --- S-02: Unit-aware validation ---
    def test_s02_valid_w_ma_va_kv_and_pf_percent_normalized(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[
                RawTelemetryReading("active_power", 150000.0, "W", self.ts),
                RawTelemetryReading("current_a", 60000.0, "mA", self.ts),
                RawTelemetryReading("apparent_power", 160000.0, "VA", self.ts),
                RawTelemetryReading("voltage_ab", 0.433, "kV", self.ts),
                RawTelemetryReading("power_factor", 95.0, "percent", self.ts),
            ],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        r = vb.records[0]
        self.assertEqual(r.active_power_kw.quality, MeasurementQuality.GOOD)
        self.assertAlmostEqual(r.active_power_kw.value, 150.0)
        self.assertEqual(r.active_power_kw.unit, "kW")
        self.assertEqual(r.active_power_kw.metadata["original_value"], 150000.0)
        self.assertEqual(r.active_power_kw.metadata["original_unit"], "W")

        self.assertEqual(r.current_a.quality, MeasurementQuality.GOOD)
        self.assertAlmostEqual(r.current_a.value, 60.0)
        self.assertEqual(r.current_a.unit, "A")

        self.assertEqual(r.apparent_power_kva.quality, MeasurementQuality.GOOD)
        self.assertAlmostEqual(r.apparent_power_kva.value, 160.0)
        self.assertEqual(r.apparent_power_kva.unit, "kVA")

        self.assertEqual(r.voltage_ab.quality, MeasurementQuality.GOOD)
        self.assertAlmostEqual(r.voltage_ab.value, 433.0)
        self.assertEqual(r.voltage_ab.unit, "V")

        self.assertEqual(r.power_factor.quality, MeasurementQuality.GOOD)
        self.assertAlmostEqual(r.power_factor.value, 0.95)
        self.assertEqual(r.power_factor.unit, "ratio")
        self.assertFalse(any(i.severity == IssueSeverity.CRITICAL for i in issues))

    def test_s02_extreme_mw_and_pf_percent_over_100_rejected(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[
                RawTelemetryReading("active_power", 120.0, "MW", self.ts),  # 120,000 kW > 100,000 kW
                RawTelemetryReading("power_factor", 105.0, "percent", self.ts),  # 1.05 > 1.0
            ],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertEqual(vb.records[0].active_power_kw.quality, MeasurementQuality.OUT_OF_RANGE)
        self.assertEqual(vb.records[0].active_power_kw.evidence, EvidenceClassification.UNKNOWN)
        self.assertEqual(vb.records[0].power_factor.quality, MeasurementQuality.BAD)
        self.assertTrue(any(i.code == "ERR_SANITY_LIMIT_EXCEEDED" for i in issues))
        self.assertTrue(any(i.code == "ERR_POWER_FACTOR_OUT_OF_BOUNDS" for i in issues))

    def test_s02_missing_unit_rejected_without_guessing(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[RawTelemetryReading("power_factor", 0.95, "", self.ts)],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertEqual(vb.records[0].power_factor.quality, MeasurementQuality.BAD)
        self.assertIsNone(vb.records[0].power_factor.value)
        self.assertTrue(any(i.code == "ERR_MISSING_UNIT" for i in issues))

    def test_s02_no_asset_spec_reports_limitation(self):
        val_no_spec = TelemetryValidator(asset_spec=None)
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[RawTelemetryReading("voltage_a", 230.0, "V", self.ts)],
        )
        _, issues = val_no_spec.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertTrue(any(i.code == "INFO_ASSET_SPEC_UNAVAILABLE" for i in issues))

    # --- S-03: Voltage measurement semantics ---
    def test_s03_line_to_line_not_aliased_to_phase_to_neutral(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[
                RawTelemetryReading("v_ab", 433.0, "V", self.ts),
                RawTelemetryReading("v_bc", 432.0, "V", self.ts),
                RawTelemetryReading("v_ca", 434.0, "V", self.ts),
            ],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        r = vb.records[0]
        # Line-to-line populated properly
        self.assertEqual(r.voltage_ab.value, 433.0)
        self.assertEqual(r.voltage_bc.value, 432.0)
        self.assertEqual(r.voltage_ca.value, 434.0)
        self.assertEqual(r.voltage_ab.quality, MeasurementQuality.GOOD)
        # Phase-to-neutral MUST remain MISSING (no aliasing or reconstruction)
        self.assertEqual(r.voltage_a.quality, MeasurementQuality.MISSING)
        self.assertIsNone(r.voltage_a.value)
        self.assertFalse(any(i.code == "OPERATIONAL_LIMIT_VOLTAGE_EXCURSION" for i in issues))

    def test_s03_mixed_phase_and_line_voltage_emits_warning_and_stays_separate(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[
                RawTelemetryReading("v_an", 250.0, "V", self.ts),
                RawTelemetryReading("v_ab", 433.0, "V", self.ts),
            ],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertEqual(vb.records[0].voltage_a.value, 250.0)
        self.assertEqual(vb.records[0].voltage_ab.value, 433.0)
        self.assertTrue(any(i.code == "WARN_MIXED_VOLTAGE_SEMANTICS" for i in issues))

    def test_s03_severe_phase_sag_uses_explicit_base(self):
        # 180 V phase-to-neutral on 433 V LL system (base = 250 V, lower = 225 V) -> excursion warning
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[RawTelemetryReading("v_an", 180.0, "V", self.ts)],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertEqual(vb.records[0].voltage_a.quality, MeasurementQuality.GOOD)
        self.assertTrue(any(i.code == "OPERATIONAL_LIMIT_VOLTAGE_EXCURSION" for i in issues))

    # --- S-04: Duplicates, flatline gaps, missing aggregates, OOR summary, status flags, calibration ---
    def test_s04_out_of_range_not_counted_as_valid(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[RawTelemetryReading("voltage_a", 250000.0, "V", self.ts)],
        )
        vb, _ = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertEqual(vb.validation_summary.valid_records, 0)
        self.assertEqual(vb.validation_summary.out_of_range_records, 1)

    def test_s04_missing_aggregate_channels_emit_issues(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[RawTelemetryReading("voltage_a", 240.0, "V", self.ts)],
        )
        _, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        missing_fields = {i.field_name for i in issues if i.code == "INFO_MISSING_TELEMETRY"}
        self.assertIn("VOLTAGE_AVG", missing_fields)
        self.assertIn("CURRENT_AVG", missing_fields)
        self.assertIn("APPARENT_POWER", missing_fields)

    def test_s04_raw_status_flag_unknown_and_calibration_expired(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[
                RawTelemetryReading("voltage_a", 240.0, "V", self.ts, raw_status_flag="MYSTERY_FLAG"),
                RawTelemetryReading("voltage_b", 240.0, "V", self.ts, raw_status_flag="CAL_EXPIRED"),
                RawTelemetryReading("voltage_c", 240.0, "V", self.ts, raw_status_flag="BAD"),
            ],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        r = vb.records[0]
        self.assertEqual(r.voltage_a.quality, MeasurementQuality.SUSPECT)
        self.assertEqual(r.voltage_a.metadata["raw_status_flag"], "MYSTERY_FLAG")
        self.assertTrue(any(i.code == "WARN_UNKNOWN_RAW_STATUS_FLAG" for i in issues))

        self.assertEqual(r.voltage_b.quality, MeasurementQuality.CALIBRATION_EXPIRED)
        self.assertEqual(r.voltage_b.evidence, EvidenceClassification.UNKNOWN)
        self.assertTrue(any(i.code == "ERR_CALIBRATION_EXPIRED" for i in issues))

        self.assertEqual(r.voltage_c.quality, MeasurementQuality.BAD)
        self.assertIsNone(r.voltage_c.value)

    def test_s04_conflicting_duplicate_mixed_none_and_unit_traceability(self):
        rec = RawTelemetryRecord(
            asset_id=self.asset_id,
            timestamp=self.ts,
            readings=[
                RawTelemetryReading("voltage_a", 240.0, "V", self.ts),
                RawTelemetryReading("voltage_a", None, "V", self.ts),
                RawTelemetryReading("voltage_b", 230.0, "V", self.ts),
                RawTelemetryReading("voltage_b", 230.0, "kV", self.ts),
            ],
        )
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, [rec]))
        self.assertEqual(vb.records[0].voltage_a.quality, MeasurementQuality.SUSPECT)
        self.assertEqual(len(vb.records[0].voltage_a.metadata.get("conflicting_readings", [])), 2)
        self.assertEqual(vb.records[0].voltage_b.quality, MeasurementQuality.SUSPECT)
        self.assertGreaterEqual(len([i for i in issues if i.code == "WARN_DUPLICATE_CONFLICTING"]), 2)

    def test_s04_flatline_resets_across_gap(self):
        # 3 readings at 0,60,120s + 1 hour gap + 3 readings at 3720,3780,3840s -> max streak is 3 (< 5)
        offsets = [0, 60, 120, 3720, 3780, 3840]
        records = [
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)
                + __import__("datetime").timedelta(seconds=off),
                readings=[
                    RawTelemetryReading(
                        "voltage_a",
                        235.0,
                        "V",
                        datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)
                        + __import__("datetime").timedelta(seconds=off),
                    )
                ],
            )
            for off in offsets
        ]
        vb, issues = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, records))
        self.assertFalse(any(i.code == "WARN_FLATLINE_DETECTED" for i in issues))
        self.assertTrue(all(r.voltage_a.quality == MeasurementQuality.GOOD for r in vb.records))

    def test_s04_flatline_breaks_on_bad_out_of_range_and_unknown_status(self):
        # 4 valid OK + 1 BAD + 4 valid OK -> streak never reaches 5
        flags_bad = ["OK", "OK", "OK", "OK", "BAD", "OK", "OK", "OK", "OK"]
        recs_bad = [
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=datetime(2026, 10, 1, 12, i, 0, tzinfo=timezone.utc),
                readings=[
                    RawTelemetryReading(
                        "voltage_a",
                        235.0,
                        "V",
                        datetime(2026, 10, 1, 12, i, 0, tzinfo=timezone.utc),
                        raw_status_flag=flag,
                    )
                ],
            )
            for i, flag in enumerate(flags_bad)
        ]
        vb_bad, issues_bad = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, recs_bad))
        self.assertFalse(any(i.code == "WARN_FLATLINE_DETECTED" for i in issues_bad))
        self.assertEqual(vb_bad.records[4].voltage_a.quality, MeasurementQuality.BAD)
        self.assertEqual(vb_bad.records[8].voltage_a.quality, MeasurementQuality.GOOD)

        # OUT_OF_RANGE and unknown flag between repeated readings also break streak
        for mid_flag, expected_q in (("OUT_OF_RANGE", MeasurementQuality.OUT_OF_RANGE), ("UNKNOWN_FLAG", MeasurementQuality.SUSPECT)):
            flags_mid = ["OK", "OK", "OK", "OK", mid_flag, "OK", "OK", "OK", "OK"]
            recs_mid = [
                RawTelemetryRecord(
                    asset_id=self.asset_id,
                    timestamp=datetime(2026, 10, 1, 13, i, 0, tzinfo=timezone.utc),
                    readings=[
                        RawTelemetryReading(
                            "voltage_a",
                            235.0,
                            "V",
                            datetime(2026, 10, 1, 13, i, 0, tzinfo=timezone.utc),
                            raw_status_flag=flag,
                        )
                    ],
                )
                for i, flag in enumerate(flags_mid)
            ]
            vb_mid, issues_mid = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, recs_mid))
            self.assertFalse(any(i.code == "WARN_FLATLINE_DETECTED" for i in issues_mid))
            self.assertEqual(vb_mid.records[4].voltage_a.quality, expected_q)

        # Valid streak of 5 AFTER an invalid reading DOES trigger flatline
        flags_after = ["OK", "BAD", "OK", "OK", "OK", "OK", "OK"]
        recs_after = [
            RawTelemetryRecord(
                asset_id=self.asset_id,
                timestamp=datetime(2026, 10, 1, 14, i, 0, tzinfo=timezone.utc),
                readings=[
                    RawTelemetryReading(
                        "voltage_a",
                        235.0,
                        "V",
                        datetime(2026, 10, 1, 14, i, 0, tzinfo=timezone.utc),
                        raw_status_flag=flag,
                    )
                ],
            )
            for i, flag in enumerate(flags_after)
        ]
        vb_after, issues_after = self.validator.validate_batch(RawTelemetryBatch(self.asset_id, 60, recs_after))
        self.assertTrue(any(i.code == "WARN_FLATLINE_DETECTED" for i in issues_after))
        self.assertEqual(vb_after.records[6].voltage_a.quality, MeasurementQuality.SUSPECT)


class TestStage32IngestionParserHardening(unittest.TestCase):
    """Comprehensive regression tests for Stage 3.2 (S-10 ingestion parser hardening)."""

    def setUp(self):
        self.asset_id = "TX-S32-01"
        self.utc = datetime(2026, 12, 22, 6, 0, 0, tzinfo=timezone.utc)
        self.ist = datetime(2026, 12, 22, 11, 30, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
        self.naive = datetime(2026, 12, 22, 6, 0, 0)

    def _payload(self, records, nominal_interval_seconds=60):
        return {
            "asset_id": self.asset_id,
            "nominal_interval_seconds": nominal_interval_seconds,
            "source_format": "JSON",
            "records": records,
        }

    # --- Timestamp tests (1-9) ---
    def test_valid_utc_timestamp_representations(self):
        payload = self._payload([
            {
                "timestamp": self.utc,
                "readings": [{"channel_tag": "v_a", "raw_value": 230.0, "source_unit": "V"}],
            },
            {
                "timestamp": "2026-12-22T06:01:00Z",
                "readings": [{"channel_tag": "v_a", "raw_value": 231.0, "source_unit": "V", "timestamp": "2026-12-22T06:01:00z"}],
            },
            {
                "timestamp": "2026-12-22T06:02:00+00:00",
                "readings": [{"channel_tag": "v_a", "raw_value": 232.0, "source_unit": "V", "timestamp": "2026-12-22T06:02:00+00:00"}],
            },
        ])
        batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=True)
        self.assertIsNotNone(batch)
        self.assertEqual(len(issues), 0)
        self.assertEqual(len(batch.records), 3)
        self.assertIsNone(batch.ingestion_timestamp)
        for rec in batch.records:
            self.assertEqual(rec.timestamp.tzinfo, timezone.utc)
            self.assertEqual(rec.readings[0].timestamp.tzinfo, timezone.utc)

    def test_record_timestamp_rejections_strict(self):
        bad_ts_cases = [
            self.naive,
            "2026-12-22T06:00:00",
            self.ist,
            "2026-12-22T11:30:00+05:30",
            "NOT_A_TIMESTAMP",
            "",
            12345,
            True,
        ]
        for bad_ts in bad_ts_cases:
            payload = self._payload([{"timestamp": bad_ts, "readings": []}])
            with self.assertRaises(TelemetryValidationError, msg=f"record ts={bad_ts!r}"):
                parse_raw_telemetry_batch(payload, strict=True)

    def test_missing_vs_malformed_record_timestamp(self):
        payload = self._payload([
            {"readings": []},
            {"timestamp": None, "readings": []},
            {"timestamp": "NOT_A_TIMESTAMP", "readings": []},
        ])
        batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=False)
        self.assertIsNotNone(batch)
        self.assertEqual(len(batch.records), 0)
        self.assertEqual(len(issues), 3)
        self.assertEqual(issues[0].code, "ERR_MISSING_TIMESTAMP")
        self.assertEqual(issues[1].code, "ERR_MISSING_TIMESTAMP")
        self.assertEqual(issues[2].code, "ERR_MALFORMED_TIMESTAMP")
        for iss in issues:
            self.assertIsNone(iss.timestamp)

    def test_malformed_reading_timestamp_strict_no_fallback_to_record_ts(self):
        for bad_r_ts in ("NOT_A_TIMESTAMP", "2026-12-22T06:00:00", "2026-12-22T11:30:00+05:30", self.naive, self.ist, 999):
            payload = self._payload([
                {
                    "timestamp": "2026-12-22T06:00:00Z",
                    "readings": [
                        {"channel_tag": "v_a", "raw_value": 230.0, "source_unit": "V", "timestamp": bad_r_ts},
                    ],
                }
            ])
            with self.assertRaises(TelemetryValidationError, msg=f"reading ts={bad_r_ts!r}"):
                parse_raw_telemetry_batch(payload, strict=True)

    def test_malformed_reading_timestamp_non_strict_issues_and_preserves_siblings(self):
        payload = self._payload([
            {
                "timestamp": "2026-12-22T06:00:00Z",
                "readings": [
                    {"channel_tag": "v_a", "raw_value": 230.0, "source_unit": "V"},
                    {"channel_tag": "v_b", "raw_value": 231.0, "source_unit": "V", "timestamp": "BAD_TS"},
                    {"channel_tag": "v_c", "raw_value": 232.0, "source_unit": "V", "timestamp": "2026-12-22T11:30:00+05:30"},
                ],
            }
        ])
        batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=False)
        self.assertIsNotNone(batch)
        self.assertEqual(len(batch.records), 1)
        self.assertEqual([r.channel_tag for r in batch.records[0].readings], ["v_a"])
        self.assertEqual(len(issues), 2)
        self.assertEqual(issues[0].code, "ERR_MALFORMED_TIMESTAMP")
        self.assertEqual(issues[0].field_name, "records[0].readings[1].timestamp")
        self.assertIn("v_b", issues[0].message)
        self.assertIsNone(issues[0].timestamp)
        self.assertEqual(issues[1].code, "ERR_NON_UTC_TIMESTAMP")
        self.assertEqual(issues[1].field_name, "records[0].readings[2].timestamp")
        self.assertIn("v_c", issues[1].message)
        self.assertIsNone(issues[1].timestamp)

    # --- Numeric tests (10-18) ---
    def test_valid_numeric_values_including_zero_negative_and_missing(self):
        payload = self._payload([
            {
                "timestamp": self.utc,
                "readings": [
                    {"channel_tag": "p", "raw_value": 100, "source_unit": "kW"},
                    {"channel_tag": "q", "raw_value": 12.5, "source_unit": "kVAR"},
                    {"channel_tag": "i_a", "raw_value": 0, "source_unit": "A"},
                    {"channel_tag": "pf", "raw_value": -0.95, "source_unit": "ratio"},
                    {"channel_tag": "v_a", "raw_value": None, "source_unit": "V"},
                    {"channel_tag": "v_b", "raw_value": "230.25", "source_unit": "V"},
                ],
            }
        ])
        batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=True)
        self.assertEqual(len(issues), 0)
        vals = {r.channel_tag: r.raw_value for r in batch.records[0].readings}
        self.assertEqual(vals["p"], 100.0)
        self.assertEqual(vals["q"], 12.5)
        self.assertEqual(vals["i_a"], 0.0)
        self.assertEqual(vals["pf"], -0.95)
        self.assertIsNone(vals["v_a"])
        self.assertEqual(vals["v_b"], 230.25)

    def test_invalid_numeric_values_rejected_strict_and_non_strict(self):
        bad_values = [
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "nan",
            "inf",
            "-inf",
            "abc",
            "",
            object(),
            {"x": 1},
            [1.0],
        ]
        for bad_val in bad_values:
            payload = self._payload([
                {
                    "timestamp": self.utc,
                    "readings": [{"channel_tag": "v_a", "raw_value": bad_val, "source_unit": "V"}],
                }
            ])
            with self.assertRaises(TelemetryValidationError, msg=f"strict raw_value={bad_val!r}"):
                parse_raw_telemetry_batch(payload, strict=True)

            batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=False)
            self.assertIsNotNone(batch)
            self.assertEqual(len(batch.records[0].readings), 0)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].code, "ERR_INVALID_NUMERIC")
            self.assertEqual(issues[0].field_name, "records[0].readings[0].raw_value")
            self.assertEqual(issues[0].timestamp, self.utc)

    # --- Sampling interval tests (19-26) ---
    def test_nominal_interval_valid_int_and_float(self):
        for good_interval in (60, 1, 0.5, 300.25, 86400.0):
            payload = self._payload([], nominal_interval_seconds=good_interval)
            batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=True)
            self.assertEqual(len(issues), 0)
            self.assertEqual(batch.nominal_interval_seconds, good_interval)

    def test_nominal_interval_invalid_rejected(self):
        bad_intervals = (0, 0.0, -60, -0.5, True, False, float("nan"), float("inf"), float("-inf"), "60", None)
        for bad_interval in bad_intervals:
            payload = self._payload([], nominal_interval_seconds=bad_interval)
            with self.assertRaises(TelemetryValidationError, msg=f"interval={bad_interval!r}"):
                parse_raw_telemetry_batch(payload, strict=True)

            batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=False)
            self.assertIsNone(batch)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].code, "ERR_INVALID_NOMINAL_INTERVAL")
            self.assertEqual(issues[0].field_name, "nominal_interval_seconds")
            self.assertIsNone(issues[0].timestamp)

    # --- Structured API / compatibility / contract tests (27-33) ---
    def test_legacy_api_retains_contract_and_raises_on_batch_errors(self):
        payload = self._payload([
            {
                "timestamp": "2026-12-22T06:00:00Z",
                "readings": [
                    {"channel_tag": "v_a", "raw_value": 230.0, "source_unit": "V"},
                    {"channel_tag": "v_b", "raw_value": True, "source_unit": "V"},
                ],
            }
        ])
        res = parse_raw_telemetry_batch(payload, strict=False)
        self.assertIsInstance(res, RawTelemetryBatch)
        self.assertEqual([r.channel_tag for r in res.records[0].readings], ["v_a"])
        self.assertIsNone(res.ingestion_timestamp)

        with self.assertRaises(TelemetryValidationError):
            parse_raw_telemetry_batch("not-a-dict", strict=False)

    def test_completely_invalid_batch_returns_none_with_issue(self):
        for bad_payload, expected_code in (
            ("not-a-dict", "ERR_INVALID_PAYLOAD"),
            ({"records": []}, "ERR_INVALID_ASSET_ID"),
            ({"asset_id": self.asset_id, "records": "bad"}, "ERR_INVALID_RECORDS"),
        ):
            batch, issues = parse_raw_telemetry_batch_with_issues(bad_payload, strict=False)
            self.assertIsNone(batch)
            self.assertEqual(len(issues), 1)
            self.assertEqual(issues[0].code, expected_code)
            self.assertIsNone(issues[0].timestamp)

    def test_partially_valid_batch_and_no_duplicate_issues(self):
        payload = self._payload([
            "not-a-record-dict",
            {
                "timestamp": "2026-12-22T06:00:00Z",
                "readings": [
                    "not-a-reading-dict",
                    {"raw_value": 230.0, "source_unit": "V"},
                    {"channel_tag": "v_a", "raw_value": 230.0, "source_unit": "V"},
                    {"channel_tag": "v_b", "raw_value": "bad", "source_unit": "V"},
                ],
            },
            {"timestamp": "2026-12-22T06:01:00Z", "readings": "not-a-list"},
        ])
        batch, issues = parse_raw_telemetry_batch_with_issues(payload, strict=False)
        self.assertIsNotNone(batch)
        self.assertEqual(len(batch.records), 1)
        self.assertEqual([r.channel_tag for r in batch.records[0].readings], ["v_a"])
        # Exactly 1 issue per rejected item (5 total)
        self.assertEqual(
            [i.code for i in issues],
            [
                "ERR_INVALID_RECORD",
                "ERR_INVALID_READING",
                "ERR_MISSING_CHANNEL_TAG",
                "ERR_INVALID_NUMERIC",
                "ERR_INVALID_READINGS",
            ],
        )
        self.assertEqual(
            [i.field_name for i in issues],
            [
                "records[0]",
                "records[1].readings[0]",
                "records[1].readings[1].channel_tag",
                "records[1].readings[3].raw_value",
                "records[2].readings",
            ],
        )

    def test_ingestion_contracts_enforce_strict_utc_and_interval(self):
        with self.assertRaises(ValueError):
            RawTelemetryReading("v_a", 230.0, "V", self.ist)
        with self.assertRaises(ValueError):
            RawTelemetryRecord(self.asset_id, self.ist)
        for bad_interval in (True, False, float("nan"), float("inf"), float("-inf"), 0, -1, 10**400, -(10**400)):
            with self.assertRaises(ValueError, msg=f"interval={bad_interval!r}"):
                RawTelemetryBatch(self.asset_id, bad_interval)
        for good_interval in (5e-324, 1e308):
            b_ok = RawTelemetryBatch(self.asset_id, good_interval)
            self.assertEqual(b_ok.nominal_interval_seconds, good_interval)
        with self.assertRaises(ValueError):
            RawTelemetryBatch(self.asset_id, 60, ingestion_timestamp=self.ist)

    def test_s15_unit_aliases_and_empty_unit_rejection(self):
        from scientific.validation.rules import MeasurementType, normalize_value_to_canonical

        self.assertEqual(normalize_value_to_canonical(MeasurementType.CURRENT_A, 500.0, "mA"), (0.5, "A"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.CURRENT_A, 2.0, "kA"), (2000.0, "A"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.REACTIVE_POWER, 3.0, "MVAR"), (3000.0, "kVAR"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.AMBIENT_TEMPERATURE, 35.0, "C"), (35.0, "degC"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.AMBIENT_TEMPERATURE, 35.0, "°C"), (35.0, "degC"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.POWER_FACTOR, 92.0, "%"), (0.92, "ratio"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.POWER_FACTOR, 92.0, "percent"), (0.92, "ratio"))
        self.assertEqual(normalize_value_to_canonical(MeasurementType.POWER_FACTOR, 0.92, "pu"), (0.92, "ratio"))
        for bad_unit in ("", "   ", "psi", "mW", "mVA", "mVAR", "degF"):
            self.assertIsNone(
                normalize_value_to_canonical(MeasurementType.ACTIVE_POWER, 10.0, bad_unit),
                msg=f"unit={bad_unit!r}",
            )

    def test_stage41_validated_telemetry_record_enforces_strict_utc(self):
        from scientific.contracts.measurement import Measurement
        from scientific.validation.contracts import ValidatedTelemetryRecord

        utc_ts = datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc)
        m = Measurement(230.0, "V", EvidenceClassification.MEASURED, MeasurementQuality.GOOD, utc_ts)
        # Valid UTC passes
        rec_ok = ValidatedTelemetryRecord(
            asset_id="TX-01",
            timestamp=utc_ts,
            voltage_a=m, voltage_b=m, voltage_c=m,
            current_a=m, current_b=m, current_c=m,
            frequency=m,
        )
        self.assertEqual(rec_ok.timestamp, utc_ts)
        # Naive, non-UTC (+05:30), and non-datetime rejected
        ist_tz = timezone(timedelta(hours=5, minutes=30))
        for bad_ts in (datetime(2026, 12, 25, 10, 0, 0), datetime(2026, 12, 25, 15, 30, 0, tzinfo=ist_tz), "2026-12-25T10:00:00Z", None):
            with self.assertRaises(ValueError, msg=f"bad_ts={bad_ts!r}"):
                ValidatedTelemetryRecord(
                    asset_id="TX-01",
                    timestamp=bad_ts,  # type: ignore[arg-type]
                    voltage_a=m, voltage_b=m, voltage_c=m,
                    current_a=m, current_b=m, current_c=m,
                    frequency=m,
                )


if __name__ == "__main__":
    unittest.main()
