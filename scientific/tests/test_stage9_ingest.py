"""
Stage 9 Python Unit & Mocked Integration Tests — Live Ingestion & Security Closure.
Distinguishes unit/mocked adapter tests from live PostgreSQL (NOT run locally).
"""

from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import unittest
import urllib.error

from scientific.api.ingest import (
    ApiKeyRecord,
    DEFAULT_LIVE_INGEST_MAX_BYTES,
    DatabaseUnavailableError,
    InMemoryIdempotencyStore,
    InMemorySiteApiKeyStore,
    IngestRateLimiter,
    LiveIngestHandler,
    MAX_API_KEY_HEADER_LEN,
    SupabasePostgrestApiKeyStore,
    SupabasePostgrestIdempotencyStore,
    generate_site_api_key,
    hash_api_key,
    verify_api_key_hash,
)
from scientific.api.service import create_fastapi_app


class _FakeResp:
    def __init__(self, status: int, body: object) -> None:
        self.status = status
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _sample_body(**overrides):
    base = {
        "asset_id": "TX-DEMO-01",
        "idempotency_key": "batch-2026-12-28-001",
        "ct_ratio": 100.0,
        "pt_ratio": 110.0,
        "readings": [
            {
                "timestamp_utc": "2026-12-28T10:00:00Z",
                "channel": "voltage_a",
                "value": 230.5,
                "unit": "V",
                "evidence": "MEASURED",
                "quality_flag": "GOOD",
                "sensor_id": "SENS-V-A",
            },
            {
                "timestamp_utc": "2026-12-28T10:15:00+00:00",
                "channel": "current_a",
                "value": 42.3,
                "unit": "A",
                "evidence": "MEASURED",
                "quality_flag": "GOOD",
                "sensor_id": "SENS-I-A",
            },
        ],
    }
    base.update(overrides)
    return base


class TestStage9LiveIngest(unittest.TestCase):
    def setUp(self) -> None:
        self.pepper = "test-pepper-placeholder"
        self.now = datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc)
        self.raw_key, self.prefix, self.key_hash = generate_site_api_key(pepper=self.pepper)
        self.revoked_key, self.rev_prefix, self.rev_hash = generate_site_api_key(pepper=self.pepper)
        self.expired_key, self.exp_prefix, self.exp_hash = generate_site_api_key(pepper=self.pepper)
        self.readonly_key, self.ro_prefix, self.ro_hash = generate_site_api_key(pepper=self.pepper)
        self.audit_events = []

        self.store = InMemorySiteApiKeyStore([
            ApiKeyRecord(
                key_id="k-valid",
                organization_id="org-alpha",
                site_id="site-north",
                key_prefix=self.prefix,
                key_hash_sha256=self.key_hash,
                scopes=("telemetry:ingest",),
            ),
            ApiKeyRecord(
                key_id="k-revoked",
                organization_id="org-alpha",
                site_id="site-north",
                key_prefix=self.rev_prefix,
                key_hash_sha256=self.rev_hash,
                revoked_at_utc=self.now - timedelta(minutes=5),
            ),
            ApiKeyRecord(
                key_id="k-expired",
                organization_id="org-alpha",
                site_id="site-north",
                key_prefix=self.exp_prefix,
                key_hash_sha256=self.exp_hash,
                expires_at_utc=self.now - timedelta(seconds=1),
            ),
            ApiKeyRecord(
                key_id="k-readonly",
                organization_id="org-alpha",
                site_id="site-north",
                key_prefix=self.ro_prefix,
                key_hash_sha256=self.ro_hash,
                scopes=("telemetry:read",),
            ),
        ])
        self.handler = LiveIngestHandler(
            key_store=self.store,
            idempotency_store=InMemoryIdempotencyStore(),
            key_pepper=self.pepper,
            audit_sink=lambda event, **fields: self.audit_events.append((event, fields)),
        )

    def test_key_hashing_constant_time(self) -> None:
        self.assertTrue(verify_api_key_hash(self.raw_key, self.key_hash, pepper=self.pepper))
        self.assertFalse(verify_api_key_hash(self.raw_key, self.key_hash, pepper="wrong-pepper"))
        self.assertFalse(verify_api_key_hash("invalid-key", self.key_hash, pepper=self.pepper))
        self.assertNotEqual(self.raw_key, hash_api_key(self.raw_key, pepper=self.pepper))

    def test_unconfigured_key_store_fails_closed_503(self) -> None:
        handler = LiveIngestHandler(audit_sink=lambda *a, **kw: None)
        status, payload = handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(),
            now_utc=self.now,
        )
        self.assertEqual(status, 503)
        self.assertEqual(payload["error_code"], "INGEST_KEY_STORE_NOT_CONFIGURED")

    def test_valid_ingest_derives_org_and_site_and_audits_without_key_leak(self) -> None:
        status, payload = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key, "X-Request-Id": "req-001"},
            body=_sample_body(),
            now_utc=self.now,
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["deduplicated"])
        self.assertEqual(payload["organization_id"], "org-alpha")
        self.assertEqual(payload["site_id"], "site-north")
        self.assertEqual(payload["persistence_status"], "NONE_DEVELOPMENT_ONLY")
        self.assertEqual(payload["readings_accepted"], 2)
        self.assertEqual(payload["request_id"], "req-001")
        self.assertNotIn(self.raw_key, str(payload))
        self.assertNotIn(self.raw_key, str(self.audit_events))
        self.assertTrue(any(ev == "ingest.accepted" for ev, _ in self.audit_events))

    def test_rejects_missing_invalid_oversized_revoked_expired_and_wrong_scope_keys(self) -> None:
        cases = [
            ({}, 401, "UNAUTHORIZED"),
            ({"Authorization": "Bearer wrong-key"}, 401, "UNAUTHORIZED"),
            ({"X-GridPulse-Ingest-Key": "k" * (MAX_API_KEY_HEADER_LEN + 1)}, 401, "UNAUTHORIZED"),
            ({"X-GridPulse-Ingest-Key": self.revoked_key}, 401, "API_KEY_REVOKED"),
            ({"X-GridPulse-Ingest-Key": self.expired_key}, 401, "API_KEY_EXPIRED"),
            ({"X-GridPulse-Ingest-Key": self.readonly_key}, 403, "FORBIDDEN"),
        ]
        for hdrs, expected_status, expected_code in cases:
            status, payload = self.handler.handle_ingest(
                headers=hdrs,
                body=_sample_body(),
                now_utc=self.now,
            )
            self.assertEqual(status, expected_status)
            self.assertEqual(payload["error_code"], expected_code)

    def test_rejects_cross_org_and_cross_site_spoofing(self) -> None:
        s1, p1 = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(organization_id="org-evil"),
            now_utc=self.now,
        )
        self.assertEqual(s1, 403)
        self.assertEqual(p1["error_code"], "FORBIDDEN_SITE_SCOPE")

        s2, p2 = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(site_id="site-south"),
            now_utc=self.now,
        )
        self.assertEqual(s2, 403)
        self.assertEqual(p2["error_code"], "FORBIDDEN_SITE_SCOPE")

    def test_rejects_invalid_timestamps_units_dimensions_ratios_and_forged_evidence(self) -> None:
        bad_bodies = [
            _sample_body(ct_ratio=0),
            _sample_body(pt_ratio=-5.0),
            _sample_body(ct_ratio=True),
            _sample_body(pt_ratio=float("nan")),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T10:00:00", "channel": "voltage_a", "value": 230.0, "unit": "V"}]),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T15:30:00+05:30", "channel": "voltage_a", "value": 230.0, "unit": "V"}]),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T10:00:00Z", "channel": "voltage_a", "value": 230.0, "unit": "banana_volts"}]),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T10:00:00Z", "channel": "voltage_a", "value": 230.0, "unit": "degC"}]),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T10:00:00Z", "channel": "frequency", "value": 50.0, "unit": "kWh"}]),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T10:00:00Z", "channel": "voltage_a", "value": 230.0, "unit": "V", "evidence": "CALCULATED"}]),
            _sample_body(readings=[{"timestamp_utc": "2026-12-28T10:00:00Z", "channel": "voltage_a", "value": float("inf"), "unit": "V"}]),
        ]
        for bad in bad_bodies:
            status, payload = self.handler.handle_ingest(
                headers={"X-GridPulse-Ingest-Key": self.raw_key},
                body=bad,
                now_utc=self.now,
            )
            self.assertEqual(status, 400, f"Expected 400 for body={bad!r}, got {status}: {payload}")

    def test_oversized_payload_rejected_413(self) -> None:
        status, payload = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(),
            raw_body_byte_length=DEFAULT_LIVE_INGEST_MAX_BYTES + 1,
            now_utc=self.now,
        )
        self.assertEqual(status, 413)
        self.assertEqual(payload["error_code"], "PAYLOAD_TOO_LARGE")

    def test_idempotency_deduplicates_same_payload_and_conflicts_on_different_payload(self) -> None:
        body1 = _sample_body(idempotency_key="retry-safe-001")
        s1, p1 = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=body1,
            now_utc=self.now,
        )
        s2, p2 = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key, "X-Request-Id": "req-retry-2"},
            body=body1,
            now_utc=self.now,
        )
        body_conflict = _sample_body(
            idempotency_key="retry-safe-001",
            readings=[{"timestamp_utc": "2026-12-28T10:00:00Z", "channel": "voltage_a", "value": 999.0, "unit": "V"}],
        )
        s3, p3 = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=body_conflict,
            now_utc=self.now,
        )
        self.assertEqual(s1, 200)
        self.assertEqual(s2, 200)
        self.assertFalse(p1["deduplicated"])
        self.assertTrue(p2["deduplicated"])
        self.assertEqual(p1["payload_sha256"], p2["payload_sha256"])
        self.assertEqual(p2["request_id"], "req-retry-2")
        self.assertEqual(s3, 409)
        self.assertEqual(p3["error_code"], "IDEMPOTENCY_CONFLICT")

    def test_run_pipeline_requires_explicit_execution_timestamp_and_matching_asset(self) -> None:
        s_missing_ts, _ = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(run_pipeline=True, pipeline_telemetry={"asset_id": "TX-DEMO-01"}),
            now_utc=self.now,
        )
        self.assertEqual(s_missing_ts, 400)

        s_mismatch, p_mismatch = self.handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(
                run_pipeline=True,
                execution_timestamp="2026-12-28T12:00:00Z",
                pipeline_telemetry={"asset_id": "TX-OTHER-99"},
            ),
            now_utc=self.now,
        )
        self.assertEqual(s_mismatch, 400)
        self.assertIn("asset_id", p_mismatch["message"])

    def test_rate_limiter_enforces_429(self) -> None:
        limiter = IngestRateLimiter(max_requests=2, window_seconds=60.0)
        handler = LiveIngestHandler(
            key_store=self.store,
            idempotency_store=InMemoryIdempotencyStore(),
            key_pepper=self.pepper,
            rate_limiter=limiter,
            audit_sink=lambda *a, **kw: None,
        )
        for i in range(2):
            st, _ = handler.handle_ingest(
                headers={"X-GridPulse-Ingest-Key": self.raw_key},
                body=_sample_body(idempotency_key=f"rl-{i}"),
                now_utc=self.now,
            )
            self.assertEqual(st, 200)
        st3, p3 = handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(idempotency_key="rl-2"),
            now_utc=self.now,
        )
        self.assertEqual(st3, 429)
        self.assertEqual(p3["error_code"], "RATE_LIMITED")

    def test_supabase_postgrest_key_store_and_unavailable_handling(self) -> None:
        fake_url = "https://gridpulse-mock.supabase.local"
        fake_key = "service-mock-key-value"

        def ok_urlopen(req, timeout=10.0):
            if req.method == "PATCH":
                return _FakeResp(204, {})
            return _FakeResp(200, [{
                "id": "k-pg-1",
                "organization_id": "org-1",
                "site_id": "site-1",
                "key_prefix": self.prefix,
                "key_hash_sha256": self.key_hash,
                "scopes": ["telemetry:ingest"],
                "expires_at_utc": None,
                "revoked_at_utc": None,
            }])

        pg_store = SupabasePostgrestApiKeyStore(
            supabase_url=fake_url,
            service_role_key=fake_key,
            urlopen_fn=ok_urlopen,
        )
        rec = pg_store.find_by_hash(self.key_hash)
        self.assertIsNotNone(rec)
        assert rec is not None
        self.assertEqual(rec.organization_id, "org-1")
        self.assertEqual(rec.site_id, "site-1")
        self.assertTrue(pg_store.revoke_key("k-pg-1", revoked_at_utc=self.now))

        def down_urlopen(req, timeout=10.0):
            raise urllib.error.URLError("db offline")

        down_store = SupabasePostgrestApiKeyStore(
            supabase_url=fake_url,
            service_role_key=fake_key,
            urlopen_fn=down_urlopen,
        )
        handler = LiveIngestHandler(key_store=down_store, audit_sink=lambda *a, **kw: None)
        st, p = handler.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(),
            now_utc=self.now,
        )
        self.assertEqual(st, 503)
        self.assertEqual(p["error_code"], "INGEST_KEY_STORE_UNAVAILABLE")

    def test_supabase_postgrest_idempotency_store_handles_409_race(self) -> None:
        fake_url = "https://gridpulse-mock.supabase.local"
        fake_key = "service-mock-key-value"
        sha = "a" * 64

        def race_urlopen(req, timeout=10.0):
            if req.method == "POST":
                raise urllib.error.HTTPError(req.full_url, 409, "Conflict", None, io.BytesIO(b""))
            return _FakeResp(200, [{
                "payload_sha256": sha,
                "response_payload": {"ok": True, "payload_sha256": sha, "readings_accepted": 2},
            }])

        idem_store = SupabasePostgrestIdempotencyStore(
            supabase_url=fake_url,
            service_role_key=fake_key,
            urlopen_fn=race_urlopen,
        )
        winner = idem_store.put("site-1", "k1", {
            "organization_id": "org-1",
            "payload_sha256": sha,
            "ok": True,
        })
        self.assertIsNotNone(winner)
        assert winner is not None
        self.assertEqual(winner["payload_sha256"], sha)

    def test_concurrent_idempotency_conflict_and_replay_via_handler(self) -> None:
        from scientific.api.ingest import IdempotencyConflictError, _extract_client_bucket_key
        import os

        fake_url = "https://gridpulse-mock.supabase.local"
        fake_key = "service-mock-key-value"
        other_sha = "f" * 64

        # Simulate concurrent race: initial get() sees empty; put() hits 409; re-read finds conflicting winner.
        gets = {"n": 0}

        def conflict_race_urlopen(req, timeout=10.0):
            if req.method == "POST":
                raise urllib.error.HTTPError(req.full_url, 409, "Conflict", None, io.BytesIO(b""))
            gets["n"] += 1
            if gets["n"] == 1:
                return _FakeResp(200, [])
            return _FakeResp(200, [{
                "payload_sha256": other_sha,
                "response_payload": {"ok": True, "payload_sha256": other_sha},
            }])

        conflict_store = SupabasePostgrestIdempotencyStore(
            supabase_url=fake_url,
            service_role_key=fake_key,
            urlopen_fn=conflict_race_urlopen,
        )
        h_conflict = LiveIngestHandler(
            key_store=self.store,
            idempotency_store=conflict_store,
            key_pepper=self.pepper,
            audit_sink=lambda event, **fields: self.audit_events.append((event, fields)),
        )
        st_c, p_c = h_conflict.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(idempotency_key="race-conflict-1"),
            now_utc=self.now,
        )
        self.assertEqual(st_c, 409)
        self.assertEqual(p_c["error_code"], "IDEMPOTENCY_CONFLICT")

        # Simulate unreadable winner after 409 -> 503 safe retry
        def empty_race_urlopen(req, timeout=10.0):
            if req.method == "POST":
                raise urllib.error.HTTPError(req.full_url, 409, "Conflict", None, io.BytesIO(b""))
            return _FakeResp(200, [])

        empty_store = SupabasePostgrestIdempotencyStore(
            supabase_url=fake_url,
            service_role_key=fake_key,
            urlopen_fn=empty_race_urlopen,
        )
        h_empty = LiveIngestHandler(
            key_store=self.store,
            idempotency_store=empty_store,
            key_pepper=self.pepper,
            audit_sink=lambda *a, **kw: None,
        )
        st_e, p_e = h_empty.handle_ingest(
            headers={"X-GridPulse-Ingest-Key": self.raw_key},
            body=_sample_body(idempotency_key="race-empty-1"),
            now_utc=self.now,
        )
        self.assertEqual(st_e, 503)
        self.assertEqual(p_e["error_code"], "IDEMPOTENCY_STORE_UNAVAILABLE")

        # InMemoryIdempotencyStore also enforces conflict on mismatched SHA-256
        mem = InMemoryIdempotencyStore()
        mem.put("s1", "k1", {"payload_sha256": "a" * 64, "ok": True})
        with self.assertRaises(IdempotencyConflictError):
            mem.put("s1", "k1", {"payload_sha256": "b" * 64, "ok": True})

        # Proxy IP validation rejects malformed forwarded IPs
        old_trust = os.environ.get("GRIDPULSE_TRUST_PROXY_HEADERS")
        old_hops = os.environ.get("GRIDPULSE_TRUST_PROXY_HOPS")
        try:
            os.environ["GRIDPULSE_TRUST_PROXY_HEADERS"] = "true"
            os.environ["GRIDPULSE_TRUST_PROXY_HOPS"] = "1"
            self.assertEqual(_extract_client_bucket_key({"x-forwarded-for": "999.999.999.999"}), "untrusted-proxy:shared")
            self.assertEqual(_extract_client_bucket_key({"x-forwarded-for": "2001:0db8:0000::1"}), "ip:2001:db8::1")
        finally:
            if old_trust is None:
                os.environ.pop("GRIDPULSE_TRUST_PROXY_HEADERS", None)
            else:
                os.environ["GRIDPULSE_TRUST_PROXY_HEADERS"] = old_trust
            if old_hops is None:
                os.environ.pop("GRIDPULSE_TRUST_PROXY_HOPS", None)
            else:
                os.environ["GRIDPULSE_TRUST_PROXY_HOPS"] = old_hops

    def test_hf_entrypoint_wires_postgrest_adapters(self) -> None:
        entry = (Path(__file__).resolve().parents[2] / "deploy" / "hf_space" / "entrypoint.py").read_text("utf-8")
        self.assertIn("SupabasePostgrestApiKeyStore", entry)
        self.assertIn("SupabasePostgrestIdempotencyStore", entry)
        self.assertIn("ingest_key_store=", entry)
        self.assertIn("ingest_idempotency_store=", entry)

    def test_fastapi_factory_raises_cleanly_when_fastapi_missing(self) -> None:
        try:
            import fastapi  # noqa: F401
        except ImportError:
            with self.assertRaises(RuntimeError):
                create_fastapi_app(service_api_key="x" * 24)


if __name__ == "__main__":
    unittest.main()
