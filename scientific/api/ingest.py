"""
GridPulse — Live Telemetry Ingestion Boundary (Stage 9 Remediated)

Provides hashed site-specific API key authentication, PostgreSQL/PostgREST
adapters (zero third-party DB driver installs), atomic idempotency with
payload SHA-256 conflict detection, dimensional channel/unit checks, bounded
single-process rate limiting, and redacted structured audit logging.

Security & Integrity Invariants:
- Plaintext API keys are NEVER stored in PostgreSQL or logged.
- Only SHA-256 hashes (optionally keyed with server-side pepper) are stored and
  compared via constant-time `hmac.compare_digest`.
- `organization_id` and `site_id` are ALWAYS derived from the verified API key
  record — caller-supplied org/site values are rejected on mismatch (403).
- Replaying an `idempotency_key` with a DIFFERENT `payload_sha256` fails 409.
- Does NOT fabricate durable telemetry DB persistence: reports
  `persistence_status="NONE_DEVELOPMENT_ONLY"` unless a verified writer persists
  readings to `public.telemetry_readings`.
"""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import sys
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Protocol, Tuple
import urllib.error
import urllib.parse
import urllib.request
import uuid

from scientific.contracts.enums import EvidenceClassification
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline

DEFAULT_LIVE_INGEST_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB
DEFAULT_LIVE_INGEST_MAX_READINGS = 10_000
DEFAULT_IDEMPOTENCY_TTL_SECONDS = 7 * 24 * 3600  # 7 days
DEFAULT_DB_TIMEOUT_SECONDS = 10.0
MAX_IDEMPOTENCY_KEY_LEN = 128
MAX_API_KEY_HEADER_LEN = 256
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]+$")
_INGEST_REQUIRED_SCOPE = "telemetry:ingest"

# Canonical units aligned with existing scientific engine measurements.
ALLOWED_SI_UNITS: frozenset[str] = frozenset({
    "V",
    "kV",
    "A",
    "W",
    "kW",
    "MW",
    "var",
    "kvar",
    "kVAR",
    "VA",
    "kVA",
    "MVA",
    "Hz",
    "degC",
    "C",
    "K",
    "ratio",
    "%",
    "Wh",
    "kWh",
})

# Dimensional compatibility rules (channel pattern -> allowed units)
_CHANNEL_UNIT_RULES: Tuple[Tuple[re.Pattern[str], frozenset[str]], ...] = (
    (re.compile(r"(^|_)(voltage|volt|v_ph|v_[abc]|v_[abc]{2})($|_)"), frozenset({"V", "kV"})),
    (re.compile(r"(^|_)(current|amp|i_ph|i_[abc]|i_n)($|_)"), frozenset({"A"})),
    (re.compile(r"(^|_)(active_power|real_power|p_kw|p_w)($|_)"), frozenset({"W", "kW", "MW"})),
    (re.compile(r"(^|_)(reactive_power|q_kvar)($|_)"), frozenset({"var", "kvar", "kVAR"})),
    (re.compile(r"(^|_)(apparent_power|s_kva)($|_)"), frozenset({"VA", "kVA", "MVA"})),
    (re.compile(r"(^|_)(power_factor|pf)($|_)"), frozenset({"ratio"})),
    (re.compile(r"(^|_)(frequency|freq|hz)($|_)"), frozenset({"Hz"})),
    (re.compile(r"(^|_)(temp|temperature|top_oil|ambient|winding)($|_)"), frozenset({"degC", "C", "K"})),
    (re.compile(r"(^|_)(energy|kwh|wh)($|_)"), frozenset({"Wh", "kWh"})),
    (re.compile(r"(^|_)(load_factor|loading_ratio)($|_)"), frozenset({"ratio", "%"})),
)

ALLOWED_INGEST_EVIDENCE: frozenset[str] = frozenset({
    EvidenceClassification.MEASURED.value,
    EvidenceClassification.UNKNOWN.value,
})

ALLOWED_INGEST_QUALITY: frozenset[str] = frozenset({
    "GOOD",
    "SUSPECT",
    "BAD",
    "MISSING",
    "UNKNOWN",
})


def _is_real_env_value(value: Optional[str]) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    low = value.strip().lower()
    return not (
        "placeholder" in low
        or "your-project" in low
        or "your_supabase" in low
    )


def _normalize_supabase_url(raw: Optional[str]) -> Optional[str]:
    if not _is_real_env_value(raw):
        return None
    assert raw is not None
    parsed = urllib.parse.urlparse(raw.strip())
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        return None
    if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1"):
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


def hash_api_key(plaintext_key: str, *, pepper: str = "") -> str:
    """Computes SHA-256 hex digest of an API key (with optional server pepper)."""
    if not isinstance(plaintext_key, str) or not plaintext_key:
        raise ValueError("plaintext_key must be a non-empty string.")
    material = f"{pepper}:{plaintext_key}" if pepper else plaintext_key
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def verify_api_key_hash(
    plaintext_key: str,
    expected_sha256_hex: str,
    *,
    pepper: str = "",
) -> bool:
    """Constant-time verification of a supplied plaintext key against stored SHA-256."""
    if not isinstance(plaintext_key, str) or not plaintext_key:
        return False
    if not isinstance(expected_sha256_hex, str) or len(expected_sha256_hex) != 64:
        return False
    actual = hash_api_key(plaintext_key, pepper=pepper)
    return hmac.compare_digest(actual, expected_sha256_hex.lower())


def generate_site_api_key(
    *,
    prefix: str = "gp_live_",
    pepper: str = "",
) -> Tuple[str, str, str]:
    """
    Generates a high-entropy site ingestion key.
    Returns `(plaintext_key_show_once, key_prefix, key_hash_sha256)`.
    NEVER persist `plaintext_key_show_once`.
    """
    secret_part = secrets.token_urlsafe(32)
    plaintext = f"{prefix}{secret_part}"
    key_prefix = plaintext[: min(12, len(plaintext))]
    digest = hash_api_key(plaintext, pepper=pepper)
    return plaintext, key_prefix, digest


def _validate_channel_unit(channel: str, unit: str) -> Optional[str]:
    low = channel.lower()
    for pattern, allowed in _CHANNEL_UNIT_RULES:
        if pattern.search(low) and unit not in allowed:
            return f"Unit '{unit}' is incompatible with channel '{channel}' (expected one of {sorted(allowed)})."
    return None


@dataclass(frozen=True)
class ApiKeyRecord:
    key_id: str
    organization_id: str
    site_id: str
    key_prefix: str
    key_hash_sha256: str
    scopes: Tuple[str, ...] = (_INGEST_REQUIRED_SCOPE,)
    expires_at_utc: Optional[datetime] = None
    revoked_at_utc: Optional[datetime] = None


class ApiKeyLookupProtocol(Protocol):
    def find_by_hash(self, key_hash_sha256: str) -> Optional[ApiKeyRecord]:
        ...


class IdempotencyStoreProtocol(Protocol):
    def get(self, site_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
        ...

    def put(self, site_id: str, idempotency_key: str, response_payload: Dict[str, Any]) -> None:
        ...


class UnconfiguredApiKeyStore:
    """Fail-closed placeholder used until PostgreSQL/PostgREST key lookup is attached."""

    configured: bool = False

    def find_by_hash(self, key_hash_sha256: str) -> Optional[ApiKeyRecord]:
        return None


class InMemorySiteApiKeyStore:
    """Development/test-only API key store storing SHA-256 hashes (never plaintext)."""

    configured: bool = True

    def __init__(self, records: Optional[List[ApiKeyRecord]] = None) -> None:
        self._by_hash: Dict[str, ApiKeyRecord] = {}
        for rec in records or []:
            self.add(rec)

    def add(self, record: ApiKeyRecord) -> None:
        if len(record.key_hash_sha256) != 64:
            raise ValueError("key_hash_sha256 must be a 64-char SHA-256 hex digest.")
        self._by_hash[record.key_hash_sha256.lower()] = record

    def find_by_hash(self, key_hash_sha256: str) -> Optional[ApiKeyRecord]:
        return self._by_hash.get(key_hash_sha256.lower())


class IdempotencyConflictError(RuntimeError):
    """Raised when an idempotency key is already owned by a different payload SHA-256."""

    def __init__(self, message: str = "Idempotency key was already used with a different payload SHA-256.") -> None:
        super().__init__(message)


class InMemoryIdempotencyStore:
    """Development/test-only idempotency cache scoped strictly by (site_id, key)."""

    def __init__(self, *, max_entries: int = 5_000) -> None:
        self._max_entries = max_entries
        self._cache: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def get(self, site_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
        hit = self._cache.get((site_id, idempotency_key))
        return json.loads(json.dumps(hit)) if hit is not None else None

    def put(self, site_id: str, idempotency_key: str, response_payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        existing = self._cache.get((site_id, idempotency_key))
        if existing is not None:
            existing_sha = str(existing.get("payload_sha256", ""))
            incoming_sha = str(response_payload.get("payload_sha256", ""))
            if not hmac.compare_digest(existing_sha, incoming_sha):
                raise IdempotencyConflictError()
            return json.loads(json.dumps(existing))
        if len(self._cache) >= self._max_entries:
            oldest = next(iter(self._cache))
            del self._cache[oldest]
        stored = json.loads(json.dumps(response_payload))
        self._cache[(site_id, idempotency_key)] = stored
        return None


class DatabaseUnavailableError(RuntimeError):
    """Raised when the PostgreSQL/PostgREST adapter cannot reach the database safely."""


def _parse_optional_db_utc(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise DatabaseUnavailableError("Malformed timestamp from database.")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class SupabasePostgrestApiKeyStore:
    """
    S9-ING-01: Zero-dependency PostgreSQL-backed ApiKeyLookupProtocol via
    Supabase PostgREST (service-role only, HTTPS enforced except localhost).
    Reads ONLY SHA-256 key hashes from public.ingestion_api_keys.
    """

    def __init__(
        self,
        *,
        supabase_url: Optional[str] = None,
        service_role_key: Optional[str] = None,
        timeout_seconds: float = DEFAULT_DB_TIMEOUT_SECONDS,
        urlopen_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._base_url = _normalize_supabase_url(supabase_url or os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL"))
        raw_key = service_role_key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        self._service_key = raw_key.strip() if _is_real_env_value(raw_key) else None
        self._timeout = timeout_seconds
        self._urlopen = urlopen_fn or urllib.request.urlopen

    @property
    def configured(self) -> bool:
        return self._base_url is not None and self._service_key is not None

    def find_by_hash(self, key_hash_sha256: str) -> Optional[ApiKeyRecord]:
        if not self.configured:
            raise DatabaseUnavailableError("Supabase PostgREST API key store is not configured.")
        if not isinstance(key_hash_sha256, str) or len(key_hash_sha256) != 64:
            return None
        query = urllib.parse.urlencode({
            "key_hash_sha256": f"eq.{key_hash_sha256.lower()}",
            "select": "id,organization_id,site_id,key_prefix,key_hash_sha256,scopes,expires_at_utc,revoked_at_utc",
            "limit": "1",
        })
        url = f"{self._base_url}/rest/v1/ingestion_api_keys?{query}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "Authorization": f"Bearer {self._service_key}",
                "apikey": str(self._service_key),
                "Accept": "application/json",
            },
        )
        try:
            with self._urlopen(req, timeout=self._timeout) as resp:
                status = getattr(resp, "status", 0)
                if status < 200 or status >= 300:
                    raise DatabaseUnavailableError(f"API key lookup failed with HTTP {status}.")
                rows = json.loads(resp.read().decode("utf-8"))
        except DatabaseUnavailableError:
            raise
        except urllib.error.HTTPError as ex:
            raise DatabaseUnavailableError(f"API key lookup rejected with HTTP {ex.code}.") from ex
        except Exception as ex:
            raise DatabaseUnavailableError("API key lookup database unreachable.") from ex

        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        if not isinstance(row, dict):
            raise DatabaseUnavailableError("Malformed API key record from database.")
        try:
            scopes_raw = row.get("scopes") or []
            scopes = tuple(str(s) for s in scopes_raw) if isinstance(scopes_raw, list) else ()
            return ApiKeyRecord(
                key_id=str(row["id"]),
                organization_id=str(row["organization_id"]),
                site_id=str(row["site_id"]),
                key_prefix=str(row["key_prefix"]),
                key_hash_sha256=str(row["key_hash_sha256"]).lower(),
                scopes=scopes,
                expires_at_utc=_parse_optional_db_utc(row.get("expires_at_utc")),
                revoked_at_utc=_parse_optional_db_utc(row.get("revoked_at_utc")),
            )
        except (KeyError, TypeError, ValueError) as ex:
            raise DatabaseUnavailableError("Incomplete API key record from database.") from ex

    def revoke_key(self, key_id: str, revoked_at_utc: Optional[datetime] = None) -> bool:
        """Marks an API key revoked for rotation/incident response."""
        if not self.configured:
            raise DatabaseUnavailableError("Supabase PostgREST API key store is not configured.")
        ts = (revoked_at_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        query = urllib.parse.urlencode({"id": f"eq.{key_id}"})
        req = urllib.request.Request(
            f"{self._base_url}/rest/v1/ingestion_api_keys?{query}",
            data=json.dumps({"revoked_at_utc": ts}).encode("utf-8"),
            method="PATCH",
            headers={
                "Authorization": f"Bearer {self._service_key}",
                "apikey": str(self._service_key),
                "Content-Type": "application/json",
            },
        )
        try:
            with self._urlopen(req, timeout=self._timeout) as resp:
                return 200 <= getattr(resp, "status", 0) < 300
        except Exception as ex:
            raise DatabaseUnavailableError("API key revocation failed.") from ex


class SupabasePostgrestIdempotencyStore:
    """
    S9-ING-01: Persistent, atomic IdempotencyStoreProtocol backed by
    public.ingestion_idempotency_keys via Supabase PostgREST.
    Handles concurrent duplicate inserts via PRIMARY KEY (site_id, idempotency_key)
    returning HTTP 409 Conflict, then fetches the winning row.
    """

    def __init__(
        self,
        *,
        supabase_url: Optional[str] = None,
        service_role_key: Optional[str] = None,
        ttl_seconds: int = DEFAULT_IDEMPOTENCY_TTL_SECONDS,
        timeout_seconds: float = DEFAULT_DB_TIMEOUT_SECONDS,
        urlopen_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._base_url = _normalize_supabase_url(supabase_url or os.environ.get("SUPABASE_URL") or os.environ.get("NEXT_PUBLIC_SUPABASE_URL"))
        raw_key = service_role_key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
        self._service_key = raw_key.strip() if _is_real_env_value(raw_key) else None
        self._ttl_seconds = ttl_seconds
        self._timeout = timeout_seconds
        self._urlopen = urlopen_fn or urllib.request.urlopen

    @property
    def configured(self) -> bool:
        return self._base_url is not None and self._service_key is not None

    def get(self, site_id: str, idempotency_key: str) -> Optional[Dict[str, Any]]:
        if not self.configured:
            raise DatabaseUnavailableError("Idempotency store is not configured.")
        now_iso = datetime.now(timezone.utc).isoformat()
        query = urllib.parse.urlencode({
            "site_id": f"eq.{site_id}",
            "idempotency_key": f"eq.{idempotency_key}",
            "expires_at_utc": f"gt.{now_iso}",
            "select": "payload_sha256,response_payload",
            "limit": "1",
        })
        req = urllib.request.Request(
            f"{self._base_url}/rest/v1/ingestion_idempotency_keys?{query}",
            method="GET",
            headers={
                "Authorization": f"Bearer {self._service_key}",
                "apikey": str(self._service_key),
                "Accept": "application/json",
            },
        )
        try:
            with self._urlopen(req, timeout=self._timeout) as resp:
                status = getattr(resp, "status", 0)
                if status < 200 or status >= 300:
                    raise DatabaseUnavailableError(f"Idempotency lookup failed with HTTP {status}.")
                rows = json.loads(resp.read().decode("utf-8"))
        except DatabaseUnavailableError:
            raise
        except Exception as ex:
            raise DatabaseUnavailableError("Idempotency database unreachable.") from ex
        if not isinstance(rows, list) or not rows:
            return None
        row = rows[0]
        payload = row.get("response_payload")
        if not isinstance(payload, dict):
            return None
        out = dict(payload)
        if isinstance(row.get("payload_sha256"), str):
            out.setdefault("payload_sha256", row["payload_sha256"])
        return out

    def _resolve_conflict(
        self,
        site_id: str,
        idempotency_key: str,
        incoming_sha256: str,
    ) -> Dict[str, Any]:
        winner = self.get(site_id, idempotency_key)
        if winner is None:
            raise DatabaseUnavailableError(
                "Idempotency conflict occurred but winning record could not be read; retry safely."
            )
        winner_sha = winner.get("payload_sha256")
        if not isinstance(winner_sha, str) or not hmac.compare_digest(winner_sha, incoming_sha256):
            raise IdempotencyConflictError()
        return winner

    def put(self, site_id: str, idempotency_key: str, response_payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not self.configured:
            raise DatabaseUnavailableError("Idempotency store is not configured.")
        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=self._ttl_seconds)
        incoming_sha = str(response_payload["payload_sha256"])
        record = {
            "organization_id": response_payload["organization_id"],
            "site_id": site_id,
            "idempotency_key": idempotency_key,
            "payload_sha256": incoming_sha,
            "response_payload": response_payload,
            "expires_at_utc": exp.isoformat(),
        }
        req = urllib.request.Request(
            f"{self._base_url}/rest/v1/ingestion_idempotency_keys",
            data=json.dumps(record).encode("utf-8"),
            method="POST",
            headers={
                "Authorization": f"Bearer {self._service_key}",
                "apikey": str(self._service_key),
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
        )
        try:
            with self._urlopen(req, timeout=self._timeout) as resp:
                status = getattr(resp, "status", 0)
                if status == 409:
                    return self._resolve_conflict(site_id, idempotency_key, incoming_sha)
                if status < 200 or status >= 300:
                    raise DatabaseUnavailableError(f"Idempotency insert failed with HTTP {status}.")
                return None
        except urllib.error.HTTPError as ex:
            if ex.code == 409:
                return self._resolve_conflict(site_id, idempotency_key, incoming_sha)
            raise DatabaseUnavailableError(f"Idempotency insert rejected with HTTP {ex.code}.") from ex
        except (IdempotencyConflictError, DatabaseUnavailableError):
            raise
        except Exception as ex:
            raise DatabaseUnavailableError("Idempotency database unreachable.") from ex


class IngestRateLimiter:
    """
    S9-ING-02: Bounded single-process sliding-window rate limiter for /v1/ingest.
    NOTE: Single-process only — does NOT claim distributed enforcement (SEC-02
    remains open for multi-instance deployments).
    """

    def __init__(
        self,
        *,
        max_requests: int = 120,
        window_seconds: float = 60.0,
        max_buckets: int = 5_000,
    ) -> None:
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._max_buckets = max_buckets
        self._buckets: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now_monotonic: Optional[float] = None) -> Tuple[bool, int]:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        cutoff = now - self._window_seconds
        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                if len(self._buckets) >= self._max_buckets:
                    # Drop oldest expired bucket only; fail closed if full of active buckets.
                    expired_key = next(
                        (k for k, v in self._buckets.items() if not v or v[-1] <= cutoff),
                        None,
                    )
                    if expired_key is None:
                        return False, max(1, int(self._window_seconds))
                    del self._buckets[expired_key]
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self._max_requests:
                retry_after = max(1, int(math.ceil(self._window_seconds - (now - dq[0]))))
                return False, retry_after
            dq.append(now)
            return True, 0


def _emit_ingest_audit(event: str, **fields: Any) -> None:
    """Emits a redacted JSON structured audit line to stderr (never plaintext keys)."""
    safe_payload = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "event": event,
    }
    for k, v in fields.items():
        if any(bad in k.lower() for bad in ("token", "secret", "password", "authorization", "raw_key", "plaintext")):
            safe_payload[k] = "[REDACTED]"
        else:
            safe_payload[k] = v
    print(json.dumps(safe_payload, sort_keys=True), file=sys.stderr)


@dataclass(frozen=True)
class ValidatedLiveReading:
    timestamp_utc: str
    channel: str
    value: float
    unit: str
    evidence: str
    quality_flag: str
    sensor_id: Optional[str] = None
    source_measurement_ref: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)


def _extract_ingest_key(norm_headers: Dict[str, str]) -> Optional[str]:
    direct = norm_headers.get("x-gridpulse-ingest-key")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    auth = norm_headers.get("authorization")
    if isinstance(auth, str) and auth.lower().startswith("bearer "):
        tok = auth[7:].strip()
        if tok:
            return tok
    return None


def _extract_client_bucket_key(norm_headers: Dict[str, str]) -> str:
    """Never trusts X-Forwarded-For unless trusted proxy mode + valid hop count + valid IP."""
    trust_raw = os.environ.get("GRIDPULSE_TRUST_PROXY_HEADERS", "").strip().lower()
    hops_raw = os.environ.get("GRIDPULSE_TRUST_PROXY_HOPS", "").strip()
    if trust_raw == "true" and hops_raw.isdigit():
        hops = int(hops_raw)
        if 1 <= hops <= 10:
            xff = norm_headers.get("x-forwarded-for", "")
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if len(parts) >= hops:
                candidate = parts[-hops]
                try:
                    return f"ip:{ipaddress.ip_address(candidate).compressed}"
                except ValueError:
                    return "untrusted-proxy:shared"
    return "untrusted-proxy:shared"


def _parse_strict_utc_iso(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a strict UTC ISO-8601 string.")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as ex:
        raise ValueError(f"{field_name} is not a valid ISO-8601 timestamp.") from ex
    if dt.tzinfo is None or dt.utcoffset() != timezone.utc.utcoffset(dt):
        raise ValueError(f"{field_name} must be strictly UTC (+00:00).")
    return dt.astimezone(timezone.utc)


def _validate_positive_finite(value: Any, field_name: str) -> Optional[float]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a strictly positive finite number.")
    num = float(value)
    if not math.isfinite(num) or num <= 0.0:
        raise ValueError(f"{field_name} must be a strictly positive finite number.")
    return num


def _resolve_request_id(norm_headers: Dict[str, str]) -> str:
    candidate = norm_headers.get("x-request-id")
    if isinstance(candidate, str):
        trimmed = candidate.strip()
        if 1 <= len(trimmed) <= 128 and _SAFE_ID_RE.fullmatch(trimmed):
            return trimmed
    return str(uuid.uuid4())


def _error(
    status: int,
    code: str,
    message: str,
    request_id: str,
    *,
    retry_after_seconds: Optional[int] = None,
) -> Tuple[int, Dict[str, Any]]:
    body: Dict[str, Any] = {
        "ok": False,
        "request_id": request_id,
        "error_code": code,
        "message": message,
    }
    if retry_after_seconds is not None:
        body["retry_after_seconds"] = retry_after_seconds
    return status, body


class LiveIngestHandler:
    """Validated site-scoped handler for `POST /v1/ingest`."""

    def __init__(
        self,
        *,
        key_store: Optional[ApiKeyLookupProtocol] = None,
        idempotency_store: Optional[IdempotencyStoreProtocol] = None,
        key_pepper: str = "",
        rate_limiter: Optional[IngestRateLimiter] = None,
        audit_sink: Optional[Callable[..., None]] = None,
        max_bytes: int = DEFAULT_LIVE_INGEST_MAX_BYTES,
        max_readings: int = DEFAULT_LIVE_INGEST_MAX_READINGS,
    ) -> None:
        self._key_store: ApiKeyLookupProtocol = key_store or UnconfiguredApiKeyStore()
        self._idempotency_store: IdempotencyStoreProtocol = idempotency_store or InMemoryIdempotencyStore()
        self._key_pepper = key_pepper
        self._rate_limiter = rate_limiter or IngestRateLimiter()
        self._audit_sink = audit_sink or _emit_ingest_audit
        self._max_bytes = max_bytes
        self._max_readings = max_readings

    def handle_ingest(
        self,
        *,
        headers: Dict[str, str],
        body: Dict[str, Any],
        raw_body_byte_length: Optional[int] = None,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[int, Dict[str, Any]]:
        norm_headers = {str(k).lower(): str(v) for k, v in dict(headers or {}).items()}
        request_id = _resolve_request_id(norm_headers)
        now = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)

        # Pre-auth bounded rate limit (safe client bucket key)
        pre_allowed, pre_retry = self._rate_limiter.allow(f"pre:{_extract_client_bucket_key(norm_headers)}")
        if not pre_allowed:
            self._audit_sink("ingest.rate_limited", request_id=request_id, status=429, error_code="RATE_LIMITED")
            return _error(429, "RATE_LIMITED", "Too many ingestion requests.", request_id, retry_after_seconds=pre_retry)

        if not getattr(self._key_store, "configured", True):
            return _error(
                503,
                "INGEST_KEY_STORE_NOT_CONFIGURED",
                "Site ingestion API key store is not configured on this server.",
                request_id,
            )

        supplied_key = _extract_ingest_key(norm_headers)
        if not supplied_key or len(supplied_key) > MAX_API_KEY_HEADER_LEN:
            self._audit_sink("ingest.auth_failed", request_id=request_id, status=401, error_code="UNAUTHORIZED")
            return _error(401, "UNAUTHORIZED", "Missing or malformed site ingestion API key.", request_id)

        candidate_hash = hash_api_key(supplied_key, pepper=self._key_pepper)
        try:
            key_record = self._key_store.find_by_hash(candidate_hash)
        except DatabaseUnavailableError:
            self._audit_sink("ingest.db_unavailable", request_id=request_id, status=503, error_code="INGEST_KEY_STORE_UNAVAILABLE")
            return _error(
                503,
                "INGEST_KEY_STORE_UNAVAILABLE",
                "Site ingestion API key store is temporarily unavailable.",
                request_id,
            )

        if key_record is None or not verify_api_key_hash(
            supplied_key, key_record.key_hash_sha256, pepper=self._key_pepper
        ):
            self._audit_sink("ingest.auth_failed", request_id=request_id, status=401, error_code="UNAUTHORIZED")
            return _error(401, "UNAUTHORIZED", "Invalid site ingestion API key.", request_id)

        if key_record.revoked_at_utc is not None:
            self._audit_sink("ingest.key_revoked", request_id=request_id, key_prefix=key_record.key_prefix, status=401)
            return _error(401, "API_KEY_REVOKED", "Site ingestion API key has been revoked.", request_id)

        if key_record.expires_at_utc is not None and key_record.expires_at_utc.astimezone(timezone.utc) <= now:
            self._audit_sink("ingest.key_expired", request_id=request_id, key_prefix=key_record.key_prefix, status=401)
            return _error(401, "API_KEY_EXPIRED", "Site ingestion API key has expired.", request_id)

        if _INGEST_REQUIRED_SCOPE not in key_record.scopes:
            self._audit_sink("ingest.forbidden_scope", request_id=request_id, key_prefix=key_record.key_prefix, status=403)
            return _error(403, "FORBIDDEN", "API key lacks required 'telemetry:ingest' scope.", request_id)

        # Per-key rate limit after auth
        key_allowed, key_retry = self._rate_limiter.allow(f"key:{key_record.key_id}")
        if not key_allowed:
            self._audit_sink("ingest.rate_limited", request_id=request_id, key_prefix=key_record.key_prefix, status=429)
            return _error(429, "RATE_LIMITED", "Rate limit exceeded for this API key.", request_id, retry_after_seconds=key_retry)

        if raw_body_byte_length is not None and raw_body_byte_length > self._max_bytes:
            return _error(
                413,
                "PAYLOAD_TOO_LARGE",
                f"Ingestion payload exceeds max allowed size of {self._max_bytes} bytes.",
                request_id,
            )

        if not isinstance(body, dict):
            return _error(400, "VALIDATION_ERROR", "Request body must be a JSON object.", request_id)

        # Enforce server-derived org/site identity: never trust caller overrides.
        supplied_org = body.get("organization_id")
        if supplied_org is not None and supplied_org != key_record.organization_id:
            self._audit_sink(
                "ingest.spoof_denied",
                request_id=request_id,
                organization_id=key_record.organization_id,
                site_id=key_record.site_id,
                key_prefix=key_record.key_prefix,
                status=403,
            )
            return _error(
                403,
                "FORBIDDEN_SITE_SCOPE",
                "Supplied organization_id does not match the authenticated API key scope.",
                request_id,
            )
        supplied_site = body.get("site_id")
        if supplied_site is not None and supplied_site != key_record.site_id:
            self._audit_sink(
                "ingest.spoof_denied",
                request_id=request_id,
                organization_id=key_record.organization_id,
                site_id=key_record.site_id,
                key_prefix=key_record.key_prefix,
                status=403,
            )
            return _error(
                403,
                "FORBIDDEN_SITE_SCOPE",
                "Supplied site_id does not match the authenticated API key scope.",
                request_id,
            )

        # Idempotency key validation (header or body)
        idem_raw = norm_headers.get("idempotency-key") or body.get("idempotency_key")
        if not isinstance(idem_raw, str) or not idem_raw.strip():
            return _error(
                400,
                "VALIDATION_ERROR",
                "idempotency_key (body or Idempotency-Key header) is required.",
                request_id,
            )
        idem_key = idem_raw.strip()
        if len(idem_key) > MAX_IDEMPOTENCY_KEY_LEN or not _SAFE_ID_RE.fullmatch(idem_key):
            return _error(
                400,
                "VALIDATION_ERROR",
                "idempotency_key must match [A-Za-z0-9._:-]+ and be <= 128 characters.",
                request_id,
            )

        asset_id = body.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id.strip() or not _SAFE_ID_RE.fullmatch(asset_id.strip()):
            return _error(
                400,
                "VALIDATION_ERROR",
                "asset_id must be a non-empty identifier matching [A-Za-z0-9._:-]+.",
                request_id,
            )
        asset_id = asset_id.strip()

        try:
            ct_ratio = _validate_positive_finite(body.get("ct_ratio"), "ct_ratio")
            pt_ratio = _validate_positive_finite(body.get("pt_ratio"), "pt_ratio")
        except ValueError as ex:
            return _error(400, "VALIDATION_ERROR", str(ex), request_id)

        readings_raw = body.get("readings")
        if not isinstance(readings_raw, list) or len(readings_raw) == 0:
            return _error(
                400,
                "VALIDATION_ERROR",
                "readings must be a non-empty JSON array.",
                request_id,
            )
        if len(readings_raw) > self._max_readings:
            return _error(
                413,
                "PAYLOAD_TOO_LARGE",
                f"readings exceeds maximum count of {self._max_readings}.",
                request_id,
            )

        validated: List[Dict[str, Any]] = []
        min_ts: Optional[datetime] = None
        max_ts: Optional[datetime] = None
        for idx, item in enumerate(readings_raw):
            if not isinstance(item, dict):
                return _error(400, "VALIDATION_ERROR", f"readings[{idx}] must be an object.", request_id)
            try:
                ts = _parse_strict_utc_iso(item.get("timestamp_utc"), f"readings[{idx}].timestamp_utc")
            except ValueError as ex:
                return _error(400, "VALIDATION_ERROR", str(ex), request_id)

            channel = item.get("channel")
            if not isinstance(channel, str) or not channel.strip():
                return _error(400, "VALIDATION_ERROR", f"readings[{idx}].channel must be non-empty.", request_id)
            channel = channel.strip()

            val = item.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    f"readings[{idx}].value must be a finite number.",
                    request_id,
                )

            unit = item.get("unit")
            if not isinstance(unit, str) or unit not in ALLOWED_SI_UNITS:
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    f"readings[{idx}].unit must be an allowed canonical SI unit.",
                    request_id,
                )

            dim_err = _validate_channel_unit(channel, unit)
            if dim_err is not None:
                return _error(400, "VALIDATION_ERROR", f"readings[{idx}]: {dim_err}", request_id)

            evidence = item.get("evidence", EvidenceClassification.MEASURED.value)
            if not isinstance(evidence, str) or evidence not in ALLOWED_INGEST_EVIDENCE:
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    f"readings[{idx}].evidence must be MEASURED or UNKNOWN on raw ingestion.",
                    request_id,
                )

            quality = item.get("quality_flag", "GOOD")
            if not isinstance(quality, str) or quality not in ALLOWED_INGEST_QUALITY:
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    f"readings[{idx}].quality_flag is invalid.",
                    request_id,
                )

            sensor_id = item.get("sensor_id")
            if sensor_id is not None and (not isinstance(sensor_id, str) or not sensor_id.strip()):
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    f"readings[{idx}].sensor_id must be a non-empty string or null.",
                    request_id,
                )

            if min_ts is None or ts < min_ts:
                min_ts = ts
            if max_ts is None or ts > max_ts:
                max_ts = ts

            validated.append({
                "timestamp_utc": ts.isoformat().replace("+00:00", "Z"),
                "channel": channel,
                "value": float(val),
                "unit": unit,
                "evidence": evidence,
                "quality_flag": quality,
                "sensor_id": sensor_id.strip() if isinstance(sensor_id, str) else None,
            })

        canonical_bytes = json.dumps(
            {
                "organization_id": key_record.organization_id,
                "site_id": key_record.site_id,
                "asset_id": asset_id,
                "ct_ratio": ct_ratio,
                "pt_ratio": pt_ratio,
                "readings": validated,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        payload_sha256 = hashlib.sha256(canonical_bytes).hexdigest()

        # S9-ING-02: Verify payload_sha256 on idempotency replay; reject conflicting payloads (409).
        try:
            cached = self._idempotency_store.get(key_record.site_id, idem_key)
        except DatabaseUnavailableError:
            return _error(
                503,
                "IDEMPOTENCY_STORE_UNAVAILABLE",
                "Idempotency store is temporarily unavailable.",
                request_id,
            )
        if cached is not None:
            cached_sha = cached.get("payload_sha256")
            if isinstance(cached_sha, str) and not hmac.compare_digest(cached_sha, payload_sha256):
                self._audit_sink(
                    "ingest.idempotency_conflict",
                    request_id=request_id,
                    organization_id=key_record.organization_id,
                    site_id=key_record.site_id,
                    key_prefix=key_record.key_prefix,
                    status=409,
                )
                return _error(
                    409,
                    "IDEMPOTENCY_CONFLICT",
                    "Idempotency key was already used with a different payload SHA-256.",
                    request_id,
                )
            replay = dict(cached)
            replay["deduplicated"] = True
            replay["request_id"] = request_id
            return 200, replay

        # Optional deterministic scientific run — requires explicit strict UTC execution_timestamp
        # separate from telemetry timestamps so retries stay deterministic.
        pipeline_summary: Optional[Dict[str, Any]] = None
        if body.get("run_pipeline") is True:
            raw_tel = body.get("pipeline_telemetry")
            if not isinstance(raw_tel, dict):
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    "pipeline_telemetry object is required when run_pipeline=true.",
                    request_id,
                )
            tel_asset = raw_tel.get("asset_id")
            if isinstance(tel_asset, str) and tel_asset.strip() and tel_asset.strip() != asset_id:
                return _error(
                    400,
                    "VALIDATION_ERROR",
                    "pipeline_telemetry.asset_id must match request asset_id.",
                    request_id,
                )
            try:
                exec_ts = _parse_strict_utc_iso(body.get("execution_timestamp"), "execution_timestamp")
                res = run_scientific_pipeline(raw_tel, ScientificPipelineConfig(execution_timestamp=exec_ts))
                pipeline_summary = {
                    "run_id": res.run_id,
                    "pipeline_version": res.pipeline_version,
                    "config_digest": res.config_digest,
                    "execution_timestamp_utc": exec_ts.isoformat().replace("+00:00", "Z"),
                    "stage_status": dict(res.stage_status),
                }
            except Exception as ex:
                return _error(400, "PIPELINE_VALIDATION_ERROR", str(ex), request_id)

        response_payload: Dict[str, Any] = {
            "ok": True,
            "request_id": request_id,
            "deduplicated": False,
            "persistence_status": "NONE_DEVELOPMENT_ONLY",
            "organization_id": key_record.organization_id,
            "site_id": key_record.site_id,
            "asset_id": asset_id,
            "idempotency_key": idem_key,
            "ct_ratio": ct_ratio,
            "pt_ratio": pt_ratio,
            "readings_accepted": len(validated),
            "time_window_start_utc": min_ts.isoformat().replace("+00:00", "Z") if min_ts else None,
            "time_window_end_utc": max_ts.isoformat().replace("+00:00", "Z") if max_ts else None,
            "payload_sha256": payload_sha256,
            "key_prefix": key_record.key_prefix,
            "pipeline_summary": pipeline_summary,
        }
        try:
            winner = self._idempotency_store.put(key_record.site_id, idem_key, response_payload)
        except IdempotencyConflictError:
            self._audit_sink(
                "ingest.idempotency_conflict",
                request_id=request_id,
                organization_id=key_record.organization_id,
                site_id=key_record.site_id,
                key_prefix=key_record.key_prefix,
                status=409,
            )
            return _error(
                409,
                "IDEMPOTENCY_CONFLICT",
                "Idempotency key was already used with a different payload SHA-256.",
                request_id,
            )
        except DatabaseUnavailableError:
            return _error(
                503,
                "IDEMPOTENCY_STORE_UNAVAILABLE",
                "Failed to persist idempotency record safely.",
                request_id,
            )
        if isinstance(winner, dict):
            replay = dict(winner)
            replay["deduplicated"] = True
            replay["request_id"] = request_id
            return 200, replay

        self._audit_sink(
            "ingest.accepted",
            request_id=request_id,
            organization_id=key_record.organization_id,
            site_id=key_record.site_id,
            asset_id=asset_id,
            key_prefix=key_record.key_prefix,
            readings_accepted=len(validated),
            payload_sha256=payload_sha256,
            status=200,
        )
        return 200, response_payload
