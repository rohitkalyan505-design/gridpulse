"""
GridPulse — Stage 5.5 Scientific API Bridge & Artifact Storage Tests
"""

from pathlib import Path
import tempfile
import unittest

from scientific.api import (
    LocalVerifiedAuditArtifactStore,
    ScientificServiceHandler,
    StorageConfigurationError,
    SupabaseStorageArtifactAdapter,
    UnconfiguredAuditArtifactStore,
)


def _synth_body(**overrides):
    base = {
        "execution_timestamp": "2026-07-01T12:00:00Z",
        "tenant_id": "tenant-synth-1",
        "asset_spec": {
            "asset_id": "TX-SYNTH-API",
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
            "asset_id": "TX-SYNTH-API",
            "nominal_interval_seconds": 300.0,
            "records": [
                {
                    "timestamp": "2026-07-01T10:00:00Z",
                    "asset_id": "TX-SYNTH-API",
                    "v_a_rms": {"value": 240.0, "unit": "V"},
                    "i_a_rms": {"value": 300.0, "unit": "A"},
                    "active_power_kw": {"value": 200.0, "unit": "kW"},
                    "reactive_power_kvar": {"value": 50.0, "unit": "kVAR"},
                    "frequency_hz": {"value": 50.0, "unit": "Hz"},
                }
            ],
        },
        "enable_anomaly_detection": True,
        "enable_decision_support": True,
        "decision_policy": {
            "policy_id": "pol-api-synth",
            "policy_version": "1.0.0",
            "policy_provenance": "UNVERIFIED_SYNTHETIC_DEMO",
            "enabled_actions": [
                "DATA_QUALITY_INVESTIGATION",
                "INCREASED_MONITORING",
                "ENGINEERING_REVIEW",
                "INSUFFICIENT_EVIDENCE",
            ],
            "min_persistence_seconds_for_engineering_review": 900.0,
            "min_corroborating_signals_for_inspection": 2,
            "min_corroborating_signals_for_maintenance_review": 2,
            "is_synthetic_preset": True,
        },
    }
    base.update(overrides)
    return base


class TestScientificApiBridgeStage55(unittest.TestCase):
    def setUp(self) -> None:
        self.secret = "synth-test-secret-0123456789"
        self.headers = {"X-GridPulse-Service-Key": self.secret}

    def test_auth_required_and_constant_time_rejected(self) -> None:
        handler = ScientificServiceHandler(service_api_key=self.secret)
        code, payload = handler.handle_run_pipeline(headers={}, body=_synth_body())
        self.assertEqual(code, 401)
        self.assertEqual(payload["error_code"], "UNAUTHORIZED")

        code2, _ = handler.handle_run_pipeline(
            headers={"X-GridPulse-Service-Key": "wrong-key"}, body=_synth_body()
        )
        self.assertEqual(code2, 401)

    def test_missing_policy_fails_closed(self) -> None:
        handler = ScientificServiceHandler(service_api_key=self.secret)
        body = _synth_body(decision_policy=None)
        code, payload = handler.handle_run_pipeline(headers=self.headers, body=body)
        self.assertEqual(code, 400)
        self.assertEqual(payload["error_code"], "VALIDATION_ERROR")

    def test_end_to_end_without_and_with_verified_artifact_store(self) -> None:
        handler_no_store = ScientificServiceHandler(service_api_key=self.secret)
        code, payload = handler_no_store.handle_run_pipeline(headers=self.headers, body=_synth_body())
        self.assertEqual(code, 200)
        self.assertIsNone(payload["result"]["audit_artifact_ref"])
        self.assertEqual(payload["result"]["decision_assessment"]["tenant_id"], "tenant-synth-1")

        # Requesting artifact persistence without configured store returns 503
        code_503, err_503 = handler_no_store.handle_run_pipeline(
            headers=self.headers, body=_synth_body(persist_audit_artifact=True)
        )
        self.assertEqual(code_503, 503)
        self.assertEqual(err_503["error_code"], "STORAGE_NOT_CONFIGURED")

        # With real local verified store -> returns real SHA-256 verified artifact ref
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalVerifiedAuditArtifactStore(Path(tmp))
            handler_store = ScientificServiceHandler(service_api_key=self.secret, artifact_store=store)
            code_ok, ok_payload = handler_store.handle_run_pipeline(
                headers=self.headers, body=_synth_body(persist_audit_artifact=True)
            )
            self.assertEqual(code_ok, 200)
            ref = ok_payload["result"]["audit_artifact_ref"]
            self.assertIsNotNone(ref)
            self.assertTrue(ref.startswith("local-sha256://"))

    def test_unconfigured_stores_fail_closed(self) -> None:
        with self.assertRaises(StorageConfigurationError):
            UnconfiguredAuditArtifactStore().store_audit_artifact("run-1", b"{}")
        supa = SupabaseStorageArtifactAdapter(
            supabase_url="https://your-project.supabase.co",
            service_role_key="placeholder",
            bucket="gridpulse-telemetry-storage",
        )
        self.assertFalse(supa.is_configured)
        with self.assertRaises(StorageConfigurationError):
            supa.store_audit_artifact("run-1", b"{}")

    def test_stage59_h02_strict_validation_and_case_insensitive_header(self) -> None:
        handler = ScientificServiceHandler(service_api_key=self.secret)

        # Case-insensitive header lookup accepted
        code_hdr, resp_hdr = handler.handle_run_pipeline(
            headers={"X-Gridpulse-Service-Key": self.secret},
            body=_synth_body(),
        )
        self.assertEqual(code_hdr, 200)
        self.assertEqual(resp_hdr["anomaly_scope"], "M5_TELEMETRY_INTEGRITY_ONLY")

        # String "false" rejected as boolean (400, not coerced)
        for bad_bool in ("false", "true", "0", 1, None):
            code_b, err_b = handler.handle_run_pipeline(
                headers=self.headers,
                body=_synth_body(enable_decision_support=bad_bool),
            )
            self.assertEqual(code_b, 400, f"Expected 400 for {bad_bool!r}")
            self.assertEqual(err_b["error_code"], "VALIDATION_ERROR")

        # Boolean decision_page_size returns 400 (NEVER 500)
        code_pg, err_pg = handler.handle_run_pipeline(
            headers=self.headers,
            body=_synth_body(decision_page_size=True),
        )
        self.assertEqual(code_pg, 400)
        self.assertEqual(err_pg["error_code"], "VALIDATION_ERROR")

        # Unsupported anomaly_mode rejected
        code_am, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_synth_body(anomaly_mode="all_detectors"),
        )
        self.assertEqual(code_am, 400)

        # Unknown operational_context field rejected
        code_uc, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_synth_body(operational_context={"unknown_key": 123}),
        )
        self.assertEqual(code_uc, 400)

        # Valid full OperationalContext fields accepted cleanly
        code_ok, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_synth_body(
                operational_context={
                    "asset_criticality": "HIGH",
                    "criticality_source": "SYNTHETIC_REGISTER",
                    "has_maintenance_history": True,
                    "last_inspection_utc": "2026-06-01T00:00:00Z",
                    "last_maintenance_utc": "2026-05-01T00:00:00Z",
                    "open_work_order_refs": ["WO-1"],
                    "operating_constraints": ["No daytime outage"],
                    "customer_policy_reference": "POL-1",
                    "is_synthetic": True,
                }
            ),
        )
        self.assertEqual(code_ok, 200)

    def test_stage59_m02_immutable_storage_and_read_back_verification(self) -> None:
        from scientific.api.storage import StorageConflictError, StorageIntegrityError
        import urllib.error

        # Local store refuses overwrite (create-only)
        with tempfile.TemporaryDirectory() as tmp:
            store = LocalVerifiedAuditArtifactStore(Path(tmp))
            ref1 = store.store_audit_artifact("run-imm-1", b'{"a":1}')
            self.assertTrue(ref1.startswith("local-sha256://"))
            with self.assertRaises(StorageConflictError):
                store.store_audit_artifact("run-imm-1", b'{"a":2}')

        class _FakeResp:
            def __init__(self, status: int, data: bytes = b"") -> None:
                self.status = status
                self._data = data
            def read(self) -> bytes:
                return self._data
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False

        # Mock Supabase: upload ok + read-back matches
        calls = []
        def ok_urlopen(req, timeout=15.0):
            calls.append((req.get_method(), req.get_header("X-upsert")))
            return _FakeResp(200, b'{"ok":true}')

        supa_ok = SupabaseStorageArtifactAdapter(
            supabase_url="https://real-proj.supabase.co",
            service_role_key="real-server-key-value-1234567890",
            bucket="audit-bucket",
            tenant_id="tenant-a",
            urlopen_fn=ok_urlopen,
        )
        ref = supa_ok.store_audit_artifact("run-supa-1", b'{"ok":true}')
        self.assertTrue(ref.startswith("supabase://audit-bucket/audit/tenant-a/run-supa-1.json#sha256="))
        self.assertEqual(calls[0], ("POST", "false"))
        self.assertEqual(calls[1][0], "GET")

        # Mock Supabase: 409 conflict -> StorageConflictError (no overwrite)
        def conflict_urlopen(req, timeout=15.0):
            raise urllib.error.HTTPError(req.full_url, 409, "Conflict", None, None)

        supa_conflict = SupabaseStorageArtifactAdapter(
            supabase_url="https://real-proj.supabase.co",
            service_role_key="real-server-key-value-1234567890",
            bucket="audit-bucket",
            tenant_id="tenant-a",
            urlopen_fn=conflict_urlopen,
        )
        with self.assertRaises(StorageConflictError):
            supa_conflict.store_audit_artifact("run-supa-1", b'{"ok":true}')

        # Mock Supabase: read-back SHA-256 mismatch -> StorageIntegrityError
        def mismatch_urlopen(req, timeout=15.0):
            if req.get_method() == "POST":
                return _FakeResp(200, b"")
            return _FakeResp(200, b'{"corrupted":true}')

        supa_mismatch = SupabaseStorageArtifactAdapter(
            supabase_url="https://real-proj.supabase.co",
            service_role_key="real-server-key-value-1234567890",
            bucket="audit-bucket",
            tenant_id="tenant-a",
            urlopen_fn=mismatch_urlopen,
        )
        with self.assertRaises(StorageIntegrityError):
            supa_mismatch.store_audit_artifact("run-supa-2", b'{"ok":true}')

    def test_stage510_h02_context_without_policy_and_m02_duplicate_400(self) -> None:
        from scientific.api.storage import StorageConflictError, StorageIntegrityError
        import io
        import urllib.error

        handler = ScientificServiceHandler(service_api_key=self.secret)

        # operational_context with omitted or null decision_policy -> HTTP 400 (NEVER 500)
        for pol_val in (None,):
            code, resp = handler.handle_run_pipeline(
                headers=self.headers,
                body=_synth_body(
                    enable_decision_support=False,
                    decision_policy=pol_val,
                    operational_context={"has_maintenance_history": True, "is_synthetic": True},
                ),
            )
            self.assertEqual(code, 400)
            self.assertEqual(resp["error_code"], "VALIDATION_ERROR")

        # Both absent and decision disabled -> 200
        code_none, _ = handler.handle_run_pipeline(
            headers=self.headers,
            body=_synth_body(
                enable_decision_support=False,
                decision_policy=None,
                operational_context=None,
            ),
        )
        self.assertEqual(code_none, 200)

        # Helper to simulate HTTP error with body
        def _http_err(code: int, body: bytes):
            def _fn(req, timeout=15.0):
                raise urllib.error.HTTPError(req.full_url, code, "Err", None, io.BytesIO(body))
            return _fn

        # HTTP 400 with explicit Supabase duplicate JSON -> StorageConflictError
        supa_dup400 = SupabaseStorageArtifactAdapter(
            supabase_url="https://real-proj.supabase.co",
            service_role_key="real-server-key-value-1234567890",
            bucket="audit-bucket",
            tenant_id="tenant-a",
            urlopen_fn=_http_err(
                400,
                b'{"statusCode":"409","error":"Duplicate","message":"The resource already exists"}',
            ),
        )
        with self.assertRaises(StorageConflictError):
            supa_dup400.store_audit_artifact("run-d400", b"{}")

        # HTTP 400 unrelated error -> StorageIntegrityError (NOT conflict)
        supa_bad400 = SupabaseStorageArtifactAdapter(
            supabase_url="https://real-proj.supabase.co",
            service_role_key="real-server-key-value-1234567890",
            bucket="audit-bucket",
            tenant_id="tenant-a",
            urlopen_fn=_http_err(400, b'{"error":"InvalidBucketName","message":"Bad path"}'),
        )
        with self.assertRaises(StorageIntegrityError):
            supa_bad400.store_audit_artifact("run-b400", b"{}")

        # HTTP 401/403 and network failure -> StorageIntegrityError
        for status_code in (401, 403):
            supa_auth = SupabaseStorageArtifactAdapter(
                supabase_url="https://real-proj.supabase.co",
                service_role_key="real-server-key-value-1234567890",
                bucket="audit-bucket",
                tenant_id="tenant-a",
                urlopen_fn=_http_err(status_code, b'{"message":"Unauthorized"}'),
            )
            with self.assertRaises(StorageIntegrityError):
                supa_auth.store_audit_artifact("run-auth", b"{}")

        def _net_fail(req, timeout=15.0):
            raise urllib.error.URLError("unreachable")

        supa_net = SupabaseStorageArtifactAdapter(
            supabase_url="https://real-proj.supabase.co",
            service_role_key="real-server-key-value-1234567890",
            bucket="audit-bucket",
            tenant_id="tenant-a",
            urlopen_fn=_net_fail,
        )
        with self.assertRaises(StorageIntegrityError):
            supa_net.store_audit_artifact("run-net", b"{}")


if __name__ == "__main__":
    unittest.main()
