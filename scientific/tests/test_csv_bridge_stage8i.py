"""
GridPulse — Stage 8I Python CSV Bridge Contract Tests (H8-02)
Verifies ScientificServiceHandler.handle_ingest_csv() directly reuses
scientific.ingestion.csv_adapter.parse_csv_telemetry() with strict schema parity.
"""

import asyncio
import csv
import json
import unittest

from scientific.api.service import (
    DEFAULT_CSV_RAW_MAX_BYTES,
    PayloadTooLargeError,
    ScientificServiceHandler,
    ServiceValidationError,
    _parse_csv_bridge_request,
    _read_bounded_json_body,
    _read_bounded_request_bytes,
)

_TEST_KEY = "stage8i-python-bridge-secret-key-0123456789"


class _FakeAsyncRequest:
    def __init__(self, headers, chunks):
        self.headers = headers
        self._chunks = chunks

    async def stream(self):
        for chunk in self._chunks:
            yield chunk


class TestCsvBridgeStage8I(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = ScientificServiceHandler(service_api_key=_TEST_KEY)
        self.headers = {"X-GridPulse-Service-Key": _TEST_KEY}

    def test_valid_csv_accepted_and_never_claims_persistence(self) -> None:
        limit_before = csv.field_size_limit()
        status, body = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "tenant_id": "tenant-8i",
                "expected_asset_id": "TX-8I-01",
                "nominal_interval_seconds": 300.0,
                "raw_csv": (
                    "asset_id,ts,v_a\n"
                    "TX-8I-01,2026-07-01T00:00:00Z,11.0\n"
                    "TX-8I-01,2026-07-01T00:05:00Z,11.1\n"
                ),
                "mapping": {
                    "asset_id_column": "asset_id",
                    "timestamp_column": "ts",
                    "measurement_columns": {"v_a": "v_a"},
                    "unit_map": {"v_a": "kV"},
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["persistence_status"], "NONE_DEVELOPMENT_ONLY")
        self.assertEqual(body["intake_status"], "ACCEPTED")
        self.assertEqual(body["rows_accepted"], 2)
        self.assertEqual(body["rows_rejected"], 0)
        self.assertEqual(len(body["raw_source_sha256"]), 64)
        self.assertEqual(csv.field_size_limit(), limit_before)

    def test_non_strict_row_isolation_reports_partially_accepted(self) -> None:
        status, body = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "expected_asset_id": "TX-8I-02",
                "nominal_interval_seconds": 300.0,
                "raw_csv": (
                    "asset_id,ts,v_a\n"
                    "TX-8I-02,2026-07-01T00:00:00Z,11.0\n"
                    "TX-8I-02,2026-07-01T00:05:00Z,not_a_number\n"
                ),
                "mapping": {
                    "asset_id_column": "asset_id",
                    "timestamp_column": "ts",
                    "measurement_columns": {"v_a": "v_a"},
                    "unit_map": {"v_a": "kV"},
                },
                "strict": False,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["intake_status"], "PARTIALLY_ACCEPTED")
        self.assertEqual(body["rows_accepted"], 1)
        self.assertEqual(body["rows_rejected"], 1)
        self.assertTrue(len(body["issues"]) >= 1)

    def test_unauthorized_and_invalid_contracts_fail_closed(self) -> None:
        # Missing/wrong key -> 401
        st_unauth, _ = self.handler.handle_ingest_csv(headers={}, body={})
        self.assertEqual(st_unauth, 401)

        # Missing nominal_interval_seconds -> 400
        st_no_int, _ = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "expected_asset_id": "TX-8I-03",
                "raw_csv": "asset_id,ts,v_a\nTX-8I-03,2026-07-01T00:00:00Z,11.0\n",
                "mapping": {
                    "asset_id_column": "asset_id",
                    "timestamp_column": "ts",
                    "measurement_columns": {"v_a": "v_a"},
                    "unit_map": {"v_a": "kV"},
                },
            },
        )
        self.assertEqual(st_no_int, 400)

        # Cross-dimension unit (Hz for voltage) -> 400
        st_bad_unit, _ = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "expected_asset_id": "TX-8I-03",
                "nominal_interval_seconds": 300.0,
                "raw_csv": "asset_id,ts,v_a\nTX-8I-03,2026-07-01T00:00:00Z,11.0\n",
                "mapping": {
                    "asset_id_column": "asset_id",
                    "timestamp_column": "ts",
                    "measurement_columns": {"v_a": "v_a"},
                    "unit_map": {"v_a": "Hz"},
                },
            },
        )
        self.assertEqual(st_bad_unit, 400)

        # Naive timestamp in strict mode -> 400 CSV_VALIDATION_ERROR
        st_naive, b_naive = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "expected_asset_id": "TX-8I-03",
                "nominal_interval_seconds": 300.0,
                "raw_csv": "asset_id,ts,v_a\nTX-8I-03,2026-07-01T00:00:00,11.0\n",
                "mapping": {
                    "asset_id_column": "asset_id",
                    "timestamp_column": "ts",
                    "measurement_columns": {"v_a": "v_a"},
                    "unit_map": {"v_a": "kV"},
                },
                "strict": True,
            },
        )
        self.assertEqual(st_naive, 400)
        self.assertEqual(b_naive["error_code"], "CSV_VALIDATION_ERROR")

    def test_asset_mismatch_rejected_not_accepted(self) -> None:
        status, body = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "expected_asset_id": "TX-8I-EXPECTED",
                "nominal_interval_seconds": 300.0,
                "raw_csv": "asset_id,ts,v_a\nTX-8I-OTHER,2026-07-01T00:00:00Z,11.0\n",
                "mapping": {
                    "asset_id_column": "asset_id",
                    "timestamp_column": "ts",
                    "measurement_columns": {"v_a": "v_a"},
                    "unit_map": {"v_a": "kV"},
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["intake_status"], "REJECTED")
        self.assertEqual(body["rows_accepted"], 0)
        self.assertEqual(body["rows_rejected"], 1)

    def test_stage8k_python_streaming_body_limits_and_raw_csv_transport(self) -> None:
        # Lying Content-Length with streamed overflow -> PayloadTooLargeError
        req_stream = _FakeAsyncRequest({"content-length": "5"}, [b"a" * 30, b"b" * 30])
        with self.assertRaises(PayloadTooLargeError):
            asyncio.run(_read_bounded_request_bytes(req_stream, 50))

        # Oversized Content-Length -> PayloadTooLargeError
        req_hdr = _FakeAsyncRequest({"content-length": "100"}, [b"ok"])
        with self.assertRaises(PayloadTooLargeError):
            asyncio.run(_read_bounded_request_bytes(req_hdr, 50))

        # Empty / malformed JSON -> ServiceValidationError
        with self.assertRaises(ServiceValidationError):
            asyncio.run(_read_bounded_json_body(_FakeAsyncRequest({}, [b"   "]), 50))
        with self.assertRaises(ServiceValidationError):
            asyncio.run(_read_bounded_json_body(_FakeAsyncRequest({}, [b"{bad"]), 50))

        # Raw text/csv transport parses adversarial quotes/newlines cleanly
        mapping_json = json.dumps({
            "asset_id_column": "asset_id",
            "timestamp_column": "ts",
            "measurement_columns": {"v_a": "v_a"},
            "unit_map": {"v_a": "kV"},
        })
        raw_req = _FakeAsyncRequest(
            {
                "content-type": "text/csv; charset=utf-8",
                "x-gridpulse-tenant-id": "tenant-raw",
                "x-gridpulse-asset-id": "TX-RAW-1",
                "x-gridpulse-interval-seconds": "300",
                "x-gridpulse-mapping": mapping_json,
                "x-gridpulse-strict": "false",
                "x-gridpulse-strict-headers": "true",
            },
            [b'asset_id,ts,v_a\n"TX-RAW-1","2026-07-01T00:00:00Z","11.0"\n'],
        )
        parsed = asyncio.run(_parse_csv_bridge_request(raw_req))
        status, body = self.handler.handle_ingest_csv(headers=self.headers, body=parsed)
        self.assertEqual(status, 200)
        self.assertEqual(body["intake_status"], "ACCEPTED")
        self.assertEqual(body["persistence_status"], "NONE_DEVELOPMENT_ONLY")

        # One byte over 10 MiB raw CSV -> PayloadTooLargeError (and handle_ingest_csv returns 413)
        over_req = _FakeAsyncRequest(
            {
                "content-type": "text/csv",
                "x-gridpulse-asset-id": "TX-RAW-1",
                "x-gridpulse-interval-seconds": "300",
                "x-gridpulse-mapping": mapping_json,
            },
            [b"a" * DEFAULT_CSV_RAW_MAX_BYTES, b"x"],
        )
        with self.assertRaises(PayloadTooLargeError):
            asyncio.run(_parse_csv_bridge_request(over_req))

        st_413, b_413 = self.handler.handle_ingest_csv(
            headers=self.headers,
            body={
                "expected_asset_id": "TX-RAW-1",
                "nominal_interval_seconds": 300,
                "raw_csv": "a" * (DEFAULT_CSV_RAW_MAX_BYTES + 1),
                "mapping": json.loads(mapping_json),
            },
        )
        self.assertEqual(st_413, 413)
        self.assertEqual(b_413["error_code"], "PAYLOAD_TOO_LARGE")


if __name__ == "__main__":
    unittest.main()
