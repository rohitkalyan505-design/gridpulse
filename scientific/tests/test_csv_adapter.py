"""
GridPulse — Stage 7B Strict CSV Telemetry Adapter Tests
All fixtures are explicitly SYNTHETIC.
"""

from datetime import datetime, timezone
import csv
import hashlib
import unittest

from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import CoolingType, InsulationClass, MeasurementQuality, WindingMaterial
from scientific.contracts.issues import ERR_ASSET_ID_MISMATCH, TelemetryValidationError
from scientific.ingestion import (
    CsvColumnMapping,
    CsvIngestionConfig,
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
    parse_csv_telemetry,
)
from scientific.ingestion.csv_adapter import SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline
from scientific.validation import TelemetryValidator


def _base_mapping(**overrides) -> CsvColumnMapping:
    base = dict(
        asset_id_column="tx_id",
        timestamp_column="ts",
        measurement_columns={
            "v_a": "voltage_a",
            "i_a": "current_a",
            "p_kw": "active_power",
            "t_amb": "ambient_temp",
        },
        unit_map={
            "v_a": "V",
            "i_a": "A",
            "p_kw": "kW",
            "t_amb": "C",
        },
        default_sensor_ids={"v_a": "MTR-V1", "i_a": "CT-I1"},
    )
    base.update(overrides)
    return CsvColumnMapping(**base)


def _base_config(**overrides) -> CsvIngestionConfig:
    base = dict(nominal_interval_seconds=300.0)
    base.update(overrides)
    return CsvIngestionConfig(**base)


class TestCsvTelemetryAdapterStage7B(unittest.TestCase):
    def test_valid_minimal_csv_and_provenance(self) -> None:
        raw = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb\n"
            "TX-CSV-1,2026-07-01T10:00:00Z,230.0,400.0,90.5,31.2\n"
            "TX-CSV-1,2026-07-01T10:05:00Z,231.0,405.0,91.0,31.4\n"
        )
        res = parse_csv_telemetry(raw, _base_mapping(), _base_config())
        self.assertIsNotNone(res.batch)
        assert res.batch is not None
        self.assertEqual(res.batch.source_format, "CSV")
        self.assertEqual(res.batch.asset_id, "TX-CSV-1")
        self.assertEqual(res.rows_processed, 2)
        self.assertEqual(res.rows_accepted, 2)
        self.assertEqual(res.rows_rejected, 0)
        self.assertEqual(res.issues, [])
        self.assertEqual(res.raw_source_sha256, hashlib.sha256(raw.encode("utf-8")).hexdigest())
        self.assertEqual(res.batch.records[0].metadata["csv_row_number"], 2)
        self.assertEqual(res.batch.records[1].metadata["csv_row_number"], 3)
        self.assertEqual(res.batch.records[0].readings[0].sensor_id, "MTR-V1")

    def test_all_supported_measurement_types_and_status_sensor_columns(self) -> None:
        mapping = CsvColumnMapping(
            asset_id_column="asset",
            timestamp_column="timestamp",
            measurement_columns={
                "va": "voltage_a",
                "vb": "voltage_b",
                "vc": "voltage_c",
                "vab": "voltage_ab",
                "ia": "current_a",
                "ib": "current_b",
                "ic": "current_c",
                "p": "active_power",
                "q": "reactive_power",
                "s": "apparent_power",
                "pf": "power_factor",
                "f": "frequency",
                "tamb": "ambient_temp",
            },
            unit_map={
                "va": "V",
                "vb": "kV",
                "vc": "V",
                "vab": "kV",
                "ia": "A",
                "ib": "mA",
                "ic": "kA",
                "p": "MW",
                "q": "kVAR",
                "s": "kVA",
                "pf": "ratio",
                "f": "Hz",
                "tamb": "degC",
            },
            sensor_id_columns={"va": "va_sensor"},
            status_flag_columns={"va": "va_flag"},
        )
        raw = (
            "asset,timestamp,va,vb,vc,vab,ia,ib,ic,p,q,s,pf,f,tamb,va_sensor,va_flag\n"
            "TX-ALL,2026-07-01T10:00:00+00:00,230,0.23,230,0.4,100,50000,0.1,0.1,0.02,102,0.98,50,30,SENS-VA,GOOD\n"
        )
        res = parse_csv_telemetry(raw, mapping, _base_config())
        self.assertIsNotNone(res.batch)
        assert res.batch is not None
        r0 = res.batch.records[0].readings[0]
        self.assertEqual(r0.sensor_id, "SENS-VA")
        self.assertEqual(r0.raw_status_flag, "GOOD")
        self.assertEqual(len(res.batch.records[0].readings), 13)

    def test_timestamp_utc_and_explicit_source_offset_conversion(self) -> None:
        # Naive timestamp rejected by default
        raw_naive = "tx_id,ts,v_a,i_a,p_kw,t_amb\nTX-1,2026-07-01T15:30:00,230,10,2,30\n"
        res_naive = parse_csv_telemetry(raw_naive, _base_mapping(), _base_config())
        self.assertIsNone(res_naive.batch)
        self.assertEqual(res_naive.issues[0].code, "ERR_TIMEZONE_NAIVE")

        # Same naive timestamp accepted ONLY when explicit source_utc_offset='+05:30' declared
        res_ist = parse_csv_telemetry(
            raw_naive,
            _base_mapping(source_utc_offset="+05:30"),
            _base_config(),
        )
        self.assertIsNotNone(res_ist.batch)
        assert res_ist.batch is not None
        self.assertEqual(
            res_ist.batch.records[0].timestamp,
            datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc),
        )

        # Mismatched offset rejected
        raw_mismatch = "tx_id,ts,v_a,i_a,p_kw,t_amb\nTX-1,2026-07-01T15:30:00+02:00,230,10,2,30\n"
        res_mm = parse_csv_telemetry(
            raw_mismatch,
            _base_mapping(source_utc_offset="+05:30"),
            _base_config(),
        )
        self.assertIsNone(res_mm.batch)
        self.assertEqual(res_mm.issues[0].code, "ERR_NON_UTC_TIMESTAMP")

        # Invalid timestamp string rejected
        raw_bad = "tx_id,ts,v_a,i_a,p_kw,t_amb\nTX-1,not-a-date,230,10,2,30\n"
        res_bad = parse_csv_telemetry(raw_bad, _base_mapping(), _base_config())
        self.assertIsNone(res_bad.batch)
        self.assertEqual(res_bad.issues[0].code, "ERR_MALFORMED_TIMESTAMP")

    def test_mapping_rejects_missing_units_unsupported_units_and_dimension_mismatch(self) -> None:
        with self.assertRaises(ValueError):
            CsvColumnMapping(
                asset_id_column="tx_id",
                timestamp_column="ts",
                measurement_columns={"v_a": "voltage_a"},
                unit_map={},  # missing unit
            )
        with self.assertRaises(ValueError):
            CsvColumnMapping(
                asset_id_column="tx_id",
                timestamp_column="ts",
                measurement_columns={"v_a": "voltage_a"},
                unit_map={"v_a": "A"},  # dimension mismatch
            )
        with self.assertRaises(ValueError):
            CsvColumnMapping(
                asset_id_column="tx_id",
                timestamp_column="ts",
                measurement_columns={"v_a": "voltage_a"},
                unit_map={"v_a": "mV"},  # unsupported unit
            )
        with self.assertRaises(ValueError):
            CsvColumnMapping(
                asset_id_column="tx_id",
                timestamp_column="ts",
                measurement_columns={"v_a": "voltage_a"},
                unit_map={"v_a": "v"},  # invalid SI casing
            )

    def test_numeric_rejects_booleans_nan_infinity_and_preserves_siblings(self) -> None:
        raw = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb\n"
            "TX-1,2026-07-01T10:00:00Z,true,NaN,Infinity,bad\n"
            "TX-1,2026-07-01T10:05:00Z,230.0,100.0,22.5,31.0\n"
            "TX-1,2026-07-01T10:10:00Z,false,-inf,20.0,30.0\n"
        )
        res = parse_csv_telemetry(raw, _base_mapping(), _base_config(strict=False))
        self.assertIsNotNone(res.batch)
        assert res.batch is not None
        self.assertEqual(res.rows_processed, 3)
        self.assertEqual(res.rows_accepted, 2)  # row 2 rejected (0 valid readings), row 3 & partial row 4 kept
        self.assertEqual(res.rows_rejected, 1)
        self.assertTrue(any("row[2].v_a" in i.field_name for i in res.issues))
        self.assertTrue(any("row[2].i_a" in i.field_name for i in res.issues))
        self.assertTrue(any("row[2].p_kw" in i.field_name for i in res.issues))
        self.assertTrue(any("row[4].v_a" in i.field_name for i in res.issues))

        with self.assertRaises(TelemetryValidationError):
            parse_csv_telemetry(raw, _base_mapping(), _base_config(strict=True))

    def test_headers_empty_quoting_mixed_assets_and_limits(self) -> None:
        mapping = _base_mapping()

        # Empty & whitespace
        self.assertEqual(parse_csv_telemetry("", mapping, _base_config()).issues[0].code, "ERR_EMPTY_CSV")
        self.assertEqual(parse_csv_telemetry("   \n ", mapping, _base_config()).issues[0].code, "ERR_EMPTY_CSV")

        # Missing required columns
        res_miss = parse_csv_telemetry("tx_id,ts,v_a\nTX-1,2026-07-01T10:00:00Z,230\n", mapping, _base_config())
        self.assertEqual(res_miss.issues[0].code, "ERR_MISSING_CSV_COLUMNS")

        # Duplicate headers
        res_dup = parse_csv_telemetry(
            "tx_id,ts,v_a,v_a,i_a,p_kw,t_amb\nTX-1,2026-07-01T10:00:00Z,230,230,10,2,30\n",
            mapping,
            _base_config(),
        )
        self.assertEqual(res_dup.issues[0].code, "ERR_DUPLICATE_CSV_HEADERS")

        # Unknown headers rejected in strict_headers=True, ignored in strict_headers=False
        raw_extra = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb,notes\n"
            "TX-1,2026-07-01T10:00:00Z,230,10,2,30,ignored-text\n"
        )
        res_uh_strict = parse_csv_telemetry(raw_extra, mapping, _base_config(strict_headers=True))
        self.assertIsNone(res_uh_strict.batch)
        self.assertEqual(res_uh_strict.issues[0].code, "ERR_UNMAPPED_CSV_HEADERS")
        self.assertEqual(res_uh_strict.unmapped_headers, ("notes",))

        res_uh_lenient = parse_csv_telemetry(raw_extra, mapping, _base_config(strict_headers=False))
        self.assertIsNotNone(res_uh_lenient.batch)
        assert res_uh_lenient.batch is not None
        self.assertEqual(len(res_uh_lenient.batch.records[0].readings), 4)
        self.assertEqual(res_uh_lenient.unmapped_headers, ("notes",))

        # Malformed quoting
        raw_quote = 'tx_id,ts,v_a,i_a,p_kw,t_amb\n"TX-1,2026-07-01T10:00:00Z,230,10,2,30\n'
        self.assertEqual(parse_csv_telemetry(raw_quote, mapping, _base_config()).issues[0].code, "ERR_MALFORMED_CSV")

        # Mixed asset IDs: non-strict rejects offending row; strict raises
        raw_mix = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb\n"
            "TX-1,2026-07-01T10:00:00Z,230,10,2,30\n"
            "TX-2,2026-07-01T10:05:00Z,231,11,2,31\n"
        )
        res_mix = parse_csv_telemetry(raw_mix, mapping, _base_config(strict=False))
        self.assertIsNotNone(res_mix.batch)
        self.assertEqual(res_mix.rows_accepted, 1)
        self.assertEqual(res_mix.rows_rejected, 1)
        self.assertEqual(res_mix.issues[0].code, ERR_ASSET_ID_MISMATCH)
        with self.assertRaises(TelemetryValidationError):
            parse_csv_telemetry(raw_mix, mapping, _base_config(strict=True))

        # Byte limit, row limit, field size limit
        raw_2rows = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb\n"
            "TX-1,2026-07-01T10:00:00Z,230,10,2,30\n"
            "TX-1,2026-07-01T10:05:00Z,231,11,2,31\n"
        )
        self.assertEqual(
            parse_csv_telemetry(raw_2rows, mapping, _base_config(max_input_bytes=20)).issues[0].code,
            "ERR_CSV_BYTE_LIMIT_EXCEEDED",
        )
        self.assertEqual(
            parse_csv_telemetry(raw_2rows, mapping, _base_config(max_rows=1)).issues[0].code,
            "ERR_CSV_ROW_LIMIT_EXCEEDED",
        )
        raw_big_field = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb\n"
            f"{'X'*50},2026-07-01T10:00:00Z,230,10,2,30\n"
        )
        self.assertEqual(
            parse_csv_telemetry(raw_big_field, mapping, _base_config(max_field_bytes=16)).issues[0].code,
            "ERR_CSV_FIELD_TOO_LARGE",
        )

    def test_digest_preserves_source_format_provenance_vs_json(self) -> None:
        raw_csv = (
            "tx_id,ts,v_a,i_a,p_kw,t_amb\n"
            "TX-DIG,2026-07-01T10:00:00Z,230.0,400.0,90.0,30.0\n"
        )
        csv_res = parse_csv_telemetry(raw_csv, _base_mapping(), _base_config())
        assert csv_res.batch is not None

        ts = datetime(2026, 7, 1, 10, 0, 0, tzinfo=timezone.utc)
        json_batch = RawTelemetryBatch(
            asset_id="TX-DIG",
            nominal_interval_seconds=300.0,
            source_format="JSON",
            records=[
                RawTelemetryRecord(
                    asset_id="TX-DIG",
                    timestamp=ts,
                    readings=[
                        RawTelemetryReading("voltage_a", 230.0, "V", ts, sensor_id="MTR-V1"),
                        RawTelemetryReading("current_a", 400.0, "A", ts, sensor_id="CT-I1"),
                        RawTelemetryReading("active_power", 90.0, "kW", ts),
                        RawTelemetryReading("ambient_temp", 30.0, "C", ts),
                    ],
                )
            ],
        )

        spec = TransformerAssetSpec(
            asset_id="TX-DIG",
            rated_power_kva=500.0,
            primary_voltage_v=11000.0,
            secondary_voltage_v=415.0,
            rated_frequency_hz=50.0,
            phases=3,
            cooling_type=CoolingType.ONAN,
            winding_material=WindingMaterial.COPPER,
            insulation_class=InsulationClass.CLASS_A_105,
            operational_limits=OperationalLimits(),
        )
        cfg = ScientificPipelineConfig(
            execution_timestamp=datetime(2026, 7, 1, 12, 0, 0, tzinfo=timezone.utc),
            asset_spec=spec,
        )

        out_csv = run_scientific_pipeline(csv_res.batch, cfg)
        out_json = run_scientific_pipeline(json_batch, cfg)

        # Normalized electrical measurement values match identically
        self.assertEqual(
            out_csv.electrical_features[0].v_a_rms.value,
            out_json.electrical_features[0].v_a_rms.value,
        )
        self.assertEqual(
            out_csv.electrical_features[0].i_a_rms.value,
            out_json.electrical_features[0].i_a_rms.value,
        )
        # Digests & run IDs intentionally differ because source_format & metadata preserve provenance
        self.assertNotEqual(out_csv.provenance.telemetry_digest, out_json.provenance.telemetry_digest)
        self.assertNotEqual(out_csv.run_id, out_json.run_id)

    def test_stage7b2_lone_surrogate_and_invalid_utf8_bytes(self) -> None:
        mapping = _base_mapping()
        surrogate_csv = "tx_id,ts,v_a,i_a,p_kw,t_amb\nTX-1,2026-07-01T10:00:00Z,\ud800,10,2,30\n"

        # Non-strict returns structured ERR_CSV_ENCODING (never leaks UnicodeEncodeError)
        res_ns = parse_csv_telemetry(surrogate_csv, mapping, _base_config(strict=False))
        self.assertIsNone(res_ns.batch)
        self.assertEqual(res_ns.issues[0].code, "ERR_CSV_ENCODING")
        self.assertEqual(res_ns.rows_processed, 0)

        # Strict raises TelemetryValidationError (never leaks raw UnicodeEncodeError)
        with self.assertRaises(TelemetryValidationError):
            parse_csv_telemetry(surrogate_csv, mapping, _base_config(strict=True))

        # Invalid UTF-8 bytes
        bad_bytes = b"tx_id,ts,v_a,i_a,p_kw,t_amb\nTX-1,2026-07-01T10:00:00Z,\xff\xfe,10,2,30\n"
        res_b = parse_csv_telemetry(bad_bytes, mapping, _base_config(strict=False))
        self.assertIsNone(res_b.batch)
        self.assertEqual(res_b.issues[0].code, "ERR_CSV_ENCODING")
        with self.assertRaises(TelemetryValidationError):
            parse_csv_telemetry(bad_bytes, mapping, _base_config(strict=True))

    def test_stage7b2_bounded_input_encoding_ascii_and_multibyte(self) -> None:
        mapping = CsvColumnMapping(
            asset_id_column="tx_id",
            timestamp_column="ts",
            measurement_columns={"v_a": "voltage_a"},
            unit_map={"v_a": "V"},
        )
        # Oversized ASCII str input
        oversized_ascii = "tx_id,ts,v_a\nTX-1,2026-07-01T10:00:00Z," + ("1" * 200) + "\n"
        res_ascii = parse_csv_telemetry(oversized_ascii, mapping, _base_config(max_input_bytes=64))
        self.assertIsNone(res_ascii.batch)
        self.assertEqual(res_ascii.issues[0].code, "ERR_CSV_BYTE_LIMIT_EXCEEDED")
        with self.assertRaises(TelemetryValidationError):
            parse_csv_telemetry(oversized_ascii, mapping, _base_config(max_input_bytes=64, strict=True))

        # Multibyte Unicode: 15 chars * 4 UTF-8 bytes = 60 bytes in asset_id (plus header/ts/val).
        # Total char length is smaller than byte length; byte limit MUST govern.
        mb_id = "\U0001f600" * 10  # 10 chars, 40 UTF-8 bytes
        mb_csv = f"tx_id,ts,v_a\n{mb_id},2026-07-01T10:00:00Z,230\n"
        char_len = len(mb_csv)
        byte_len = len(mb_csv.encode("utf-8"))
        self.assertLess(char_len, byte_len)

        # Limit between char_len and byte_len MUST reject (proves byte limit, not char limit)
        res_mb_reject = parse_csv_telemetry(mb_csv, mapping, _base_config(max_input_bytes=byte_len - 1))
        self.assertIsNone(res_mb_reject.batch)
        self.assertEqual(res_mb_reject.issues[0].code, "ERR_CSV_BYTE_LIMIT_EXCEEDED")

        # Exact byte limit MUST accept
        res_mb_ok = parse_csv_telemetry(mb_csv, mapping, _base_config(max_input_bytes=byte_len))
        self.assertIsNotNone(res_mb_ok.batch)
        assert res_mb_ok.batch is not None
        self.assertEqual(res_mb_ok.batch.asset_id, mb_id)

        # Oversized bytes with lone surrogate past limit still hits byte limit safely without full encode
        mb_then_surrogate = ("a" * 100) + "\ud800"
        res_early = parse_csv_telemetry(mb_then_surrogate, mapping, _base_config(max_input_bytes=16))
        self.assertIsNone(res_early.batch)
        self.assertEqual(res_early.issues[0].code, "ERR_CSV_BYTE_LIMIT_EXCEEDED")

    def test_stage7b2_field_limit_ceiling_and_no_global_mutation(self) -> None:
        mapping = CsvColumnMapping(
            asset_id_column="tx_id",
            timestamp_column="ts",
            measurement_columns={"v_a": "voltage_a"},
            unit_map={"v_a": "V"},
        )
        initial_limit = csv.field_size_limit()
        self.assertEqual(initial_limit, SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT)

        # (c) Configured limit above supported parser ceiling rejected explicitly
        with self.assertRaises(ValueError):
            _base_config(max_field_bytes=SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT + 1)

        # (a) Field at exact supported ceiling passes field-size check (in unmapped note col)
        at_ceiling = "X" * SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT
        raw_ok = f"tx_id,ts,v_a,notes\nTX-1,2026-07-01T10:00:00Z,230,{at_ceiling}\n"
        res_ok = parse_csv_telemetry(
            raw_ok,
            mapping,
            _base_config(
                strict_headers=False,
                max_field_bytes=SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT,
                max_input_bytes=SUPPORTED_CSV_PARSER_FIELD_CHAR_LIMIT + 1024,
            ),
        )
        self.assertIsNotNone(res_ok.batch)
        self.assertEqual(res_ok.rows_accepted, 1)

        # (b) Field exceeding parser ceiling (150 KB) classified as ERR_CSV_FIELD_TOO_LARGE,
        # NOT ERR_MALFORMED_CSV, even when max_field_bytes is smaller (4096)
        over_ceiling = "X" * 150_000
        raw_over = f"tx_id,ts,v_a,notes\nTX-1,2026-07-01T10:00:00Z,230,{over_ceiling}\n"
        res_over = parse_csv_telemetry(
            raw_over,
            mapping,
            _base_config(strict_headers=False, max_field_bytes=4_096),
        )
        self.assertIsNone(res_over.batch)
        self.assertEqual(res_over.issues[0].code, "ERR_CSV_FIELD_TOO_LARGE")

        # Oversized header exceeding parser ceiling also classified as ERR_CSV_FIELD_TOO_LARGE
        raw_big_hdr = f"tx_id,ts,v_a,{over_ceiling}\nTX-1,2026-07-01T10:00:00Z,230,ok\n"
        res_big_hdr = parse_csv_telemetry(
            raw_big_hdr,
            mapping,
            _base_config(strict_headers=False, max_field_bytes=4_096),
        )
        self.assertIsNone(res_big_hdr.batch)
        self.assertEqual(res_big_hdr.issues[0].code, "ERR_CSV_FIELD_TOO_LARGE")

        # Multibyte field whose char len < limit but UTF-8 byte len > max_field_bytes rejected
        mb_note = "\U0001f600" * 5  # 5 chars, 20 bytes
        raw_mb_field = f"tx_id,ts,v_a,notes\nTX-1,2026-07-01T10:00:00Z,230,{mb_note}\n"
        res_mb_field = parse_csv_telemetry(
            raw_mb_field,
            mapping,
            _base_config(strict_headers=False, max_field_bytes=16),
        )
        self.assertIsNone(res_mb_field.batch)
        self.assertEqual(res_mb_field.issues[0].code, "ERR_CSV_FIELD_TOO_LARGE")

        # (d) Global csv.field_size_limit() untouched
        self.assertEqual(csv.field_size_limit(), initial_limit)

    def test_stage7b2_asset_id_control_chars_and_multiline_numbering(self) -> None:
        mapping = CsvColumnMapping(
            asset_id_column="tx_id",
            timestamp_column="ts",
            measurement_columns={"v_a": "voltage_a"},
            unit_map={"v_a": "V"},
        )

        # Control characters (LF, CR, NUL, TAB, DEL, C1) in asset_id rejected
        for bad_id in ('"TX\n1"', '"TX\r1"', '"TX\x001"', '"TX\t1"', '"TX\x7f1"', '"TX\x851"'):
            raw_bad = f"tx_id,ts,v_a\n{bad_id},2026-07-01T10:00:00Z,230\nTX-OK,2026-07-01T10:05:00Z,231\n"
            res = parse_csv_telemetry(raw_bad, mapping, _base_config(strict=False))
            self.assertIsNotNone(res.batch)
            assert res.batch is not None
            self.assertEqual(res.batch.asset_id, "TX-OK")
            self.assertEqual(res.rows_accepted, 1)
            self.assertEqual(res.rows_rejected, 1)
            self.assertEqual(res.issues[0].code, "ERR_INVALID_ASSET_ID")

        # Quoted multiline unmapped field: logical csv_row_number vs physical csv_physical_line
        raw_ml = (
            'tx_id,ts,v_a,notes\n'
            'TX-1,2026-07-01T10:00:00Z,230,"lineA\nlineB"\n'
            'TX-1,2026-07-01T10:05:00Z,231,ok\n'
            'TX-BAD,2026-07-01T10:10:00Z,232,bad-asset\n'
        )
        res_ml = parse_csv_telemetry(raw_ml, mapping, _base_config(strict_headers=False))
        self.assertIsNotNone(res_ml.batch)
        assert res_ml.batch is not None
        self.assertEqual(res_ml.rows_accepted, 2)
        self.assertEqual(res_ml.rows_rejected, 1)
        self.assertEqual(res_ml.batch.records[0].metadata["csv_row_number"], 2)
        self.assertEqual(res_ml.batch.records[0].metadata["csv_physical_line"], 2)
        self.assertEqual(res_ml.batch.records[1].metadata["csv_row_number"], 3)
        self.assertEqual(res_ml.batch.records[1].metadata["csv_physical_line"], 4)
        self.assertEqual(res_ml.issues[0].code, ERR_ASSET_ID_MISMATCH)
        self.assertIn("Record 4", res_ml.issues[0].message)
        self.assertIn("line 5", res_ml.issues[0].message)

    def test_stage7b2_bom_empty_headers_numeric_overflow_and_no_quality_upgrade(self) -> None:
        mapping = CsvColumnMapping(
            asset_id_column="tx_id",
            timestamp_column="ts",
            measurement_columns={"v_a": "voltage_a"},
            unit_map={"v_a": "V"},
            status_flag_columns={"v_a": "flag"},
        )

        # UTF-8 BOM handled deterministically while preserving raw bytes SHA-256
        bom_bytes = b"\xef\xbb\xbftx_id,ts,v_a,flag\nTX-BOM,2026-07-01T10:00:00Z,230,GOOD\n"
        res_bom = parse_csv_telemetry(bom_bytes, mapping, _base_config())
        self.assertIsNotNone(res_bom.batch)
        assert res_bom.batch is not None
        self.assertEqual(res_bom.batch.asset_id, "TX-BOM")
        self.assertEqual(res_bom.raw_source_sha256, hashlib.sha256(bom_bytes).hexdigest())

        # BOM-only input fails cleanly with ERR_EMPTY_CSV
        res_bom_only = parse_csv_telemetry(b"\xef\xbb\xbf", mapping, _base_config())
        self.assertIsNone(res_bom_only.batch)
        self.assertEqual(res_bom_only.issues[0].code, "ERR_EMPTY_CSV")

        # Empty / trailing blank headers rejected in both strict_headers modes
        for hdr_csv in (
            "tx_id,ts,v_a,flag,\nTX-1,2026-07-01T10:00:00Z,230,GOOD,\n",
            "tx_id,ts,v_a,flag,   \nTX-1,2026-07-01T10:00:00Z,230,GOOD,x\n",
            ",tx_id,ts,v_a,flag\n,TX-1,2026-07-01T10:00:00Z,230,GOOD\n",
        ):
            for sh in (True, False):
                res_eh = parse_csv_telemetry(
                    hdr_csv,
                    mapping,
                    _base_config(strict_headers=sh, strict=False),
                )
                self.assertIsNone(res_eh.batch)
                self.assertEqual(res_eh.issues[0].code, "ERR_EMPTY_CSV_HEADER")
            with self.assertRaises(TelemetryValidationError):
                parse_csv_telemetry(hdr_csv, mapping, _base_config(strict_headers=False, strict=True))

        # 1e500 float overflow rejected as ERR_INVALID_NUMERIC
        raw_ovf = "tx_id,ts,v_a,flag\nTX-1,2026-07-01T10:00:00Z,1e500,GOOD\n"
        res_ovf = parse_csv_telemetry(raw_ovf, mapping, _base_config(strict=False))
        self.assertIsNone(res_ovf.batch)
        self.assertEqual(res_ovf.rows_rejected, 1)
        self.assertEqual(res_ovf.issues[0].code, "ERR_INVALID_NUMERIC")

        # status_flag='GOOD' CANNOT upgrade an OUT_OF_RANGE value (999999 V)
        raw_oor = "tx_id,ts,v_a,flag\nTX-1,2026-07-01T10:00:00Z,999999,GOOD\n"
        res_oor = parse_csv_telemetry(raw_oor, mapping, _base_config())
        self.assertIsNotNone(res_oor.batch)
        assert res_oor.batch is not None
        validated, v_issues = TelemetryValidator().validate_batch(res_oor.batch)
        self.assertEqual(
            validated.records[0].voltage_a.quality,
            MeasurementQuality.OUT_OF_RANGE,
        )
        self.assertTrue(any(i.code == "ERR_SANITY_LIMIT_EXCEEDED" for i in v_issues))


if __name__ == "__main__":
    unittest.main()
