"""
GridPulse — Scientific & Audit Artifact Storage Implementations (Stage 5.5 / 5.9)
Implements immutable create-only AuditArtifactStore backends:
- UnconfiguredAuditArtifactStore: fails closed (never fabricates artifact refs).
- LocalVerifiedAuditArtifactStore: atomic create-only write + SHA-256 read-back verification.
- SupabaseStorageArtifactAdapter: server-only HTTP adapter for Supabase Storage ONLY
  (x-upsert: false create-only + mandatory GET read-back SHA-256 verification).
"""

import hashlib
import os
from pathlib import Path
import re
from typing import Dict, Optional
import urllib.error
import urllib.request

from scientific.anomaly.serialization import AuditArtifactStore

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class StorageConfigurationError(RuntimeError):
    """Raised when artifact storage credentials or configuration are missing/invalid."""


class StorageConflictError(RuntimeError):
    """Raised when attempting to overwrite an immutable audit artifact that already exists."""


class StorageIntegrityError(RuntimeError):
    """Raised when uploaded artifact read-back verification fails."""


def _is_supabase_duplicate_response(status: int, body_bytes: bytes) -> bool:
    """
    Conservatively recognizes documented Supabase Storage duplicate-object responses:
    - HTTP 409 Conflict
    - HTTP 400 ONLY when JSON body explicitly indicates statusCode 409 / error 'Duplicate'
      / message containing 'already exists' or 'duplicate'.
    Unrelated HTTP 400 / 401 / 403 / non-JSON errors return False.
    """
    if status == 409:
        return True
    if status != 400 or not body_bytes:
        return False
    import json

    try:
        parsed = json.loads(body_bytes.decode("utf-8", errors="strict"))
    except (ValueError, UnicodeDecodeError):
        return False
    if not isinstance(parsed, dict):
        return False
    sc = parsed.get("statusCode")
    if sc == 409 or sc == "409":
        return True
    err = parsed.get("error")
    if isinstance(err, str) and err.strip().lower() == "duplicate":
        return True
    msg = parsed.get("message")
    if isinstance(msg, str) and re.search(r"\b(?:already exists|duplicate)\b", msg, re.IGNORECASE):
        return True
    return False


def _validate_identifier(value: str, label: str) -> str:
    if not isinstance(value, str) or not value or not _SAFE_ID_RE.fullmatch(value) or ".." in value:
        raise ValueError(f"Invalid {label}: must match [A-Za-z0-9._-]+ without '..'.")
    return value


class UnconfiguredAuditArtifactStore(AuditArtifactStore):
    """Safe fail-closed placeholder when no artifact store is configured."""

    def store_audit_artifact(self, run_id: str, payload_json_bytes: bytes) -> str:
        raise StorageConfigurationError(
            "Audit artifact storage is not configured. Configure Supabase Storage credentials "
            "or attach a verified AuditArtifactStore; audit_artifact_ref must remain null."
        )


class LocalVerifiedAuditArtifactStore(AuditArtifactStore):
    """
    Local filesystem AuditArtifactStore for testing and offline verification.
    Enforces create-only immutability (never overwrites existing artifacts) and
    verifies SHA-256 read-back before returning an artifact URI.
    """

    def __init__(self, root_dir: Path) -> None:
        self._root = Path(root_dir).resolve()
        self._root.mkdir(parents=True, exist_ok=True)

    def store_audit_artifact(self, run_id: str, payload_json_bytes: bytes) -> str:
        safe_run = _validate_identifier(run_id, "run_id")
        if not isinstance(payload_json_bytes, (bytes, bytearray)):
            raise TypeError("payload_json_bytes must be bytes.")
        raw = bytes(payload_json_bytes)
        expected_sha = hashlib.sha256(raw).hexdigest()
        target = (self._root / f"{safe_run}.json").resolve()
        if target.parent != self._root:
            raise ValueError("Resolved artifact path escaped root_dir.")
        try:
            with open(target, "xb") as fh:
                fh.write(raw)
        except FileExistsError as ex:
            raise StorageConflictError(
                f"Immutable audit artifact already exists for run_id={safe_run!r}; overwrite denied."
            ) from ex
        actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
        if actual_sha != expected_sha:
            target.unlink(missing_ok=True)
            raise StorageIntegrityError(
                f"Read-back SHA-256 mismatch for {safe_run}: expected {expected_sha}, got {actual_sha}."
            )
        return f"local-sha256://{expected_sha}/{target.name}"


class SupabaseStorageArtifactAdapter(AuditArtifactStore):
    """
    Server-only Supabase Storage adapter (file/blob storage ONLY; never database).
    - Enforces create-only upload (x-upsert: false) to prevent silent overwrites.
    - Reads the uploaded object back and verifies SHA-256 digest before returning a reference.
    - Fails closed when credentials are absent or verification fails.
    """

    def __init__(
        self,
        *,
        supabase_url: Optional[str] = None,
        service_role_key: Optional[str] = None,
        bucket: Optional[str] = None,
        tenant_id: Optional[str] = None,
        timeout_seconds: float = 15.0,
        urlopen_fn=None,
    ) -> None:
        self._url = (
            supabase_url
            or os.environ.get("SUPABASE_URL")
            or os.environ.get("NEXT_PUBLIC_SUPABASE_URL")
            or ""
        ).rstrip("/")
        self._key = service_role_key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
        self._bucket = bucket or os.environ.get("SUPABASE_STORAGE_BUCKET") or ""
        self._tenant_id = tenant_id
        self._timeout = timeout_seconds
        self._urlopen = urlopen_fn or urllib.request.urlopen

    @property
    def is_configured(self) -> bool:
        return (
            bool(self._url)
            and bool(self._key)
            and bool(self._bucket)
            and "your-project" not in self._url
            and "placeholder" not in self._key.lower()
        )

    def store_audit_artifact(self, run_id: str, payload_json_bytes: bytes) -> str:
        if not self.is_configured:
            raise StorageConfigurationError(
                "Supabase Storage is not configured with real server-side credentials."
            )
        safe_run = _validate_identifier(run_id, "run_id")
        tenant_prefix = (
            _validate_identifier(self._tenant_id, "tenant_id") if self._tenant_id else "unscoped"
        )
        raw = bytes(payload_json_bytes)
        expected_sha = hashlib.sha256(raw).hexdigest()
        object_path = f"audit/{tenant_prefix}/{safe_run}.json"
        endpoint = f"{self._url}/storage/v1/object/{self._bucket}/{object_path}"

        # 1. Create-only upload (x-upsert: false) — never overwrite prior audit artifacts
        put_req = urllib.request.Request(
            endpoint,
            data=raw,
            method="POST",
            headers={
                "Authorization": f"Bearer {self._key}",
                "apikey": self._key,
                "Content-Type": "application/json",
                "x-upsert": "false",
            },
        )
        try:
            with self._urlopen(put_req, timeout=self._timeout) as resp:
                status = getattr(resp, "status", 0)
                if status == 409:
                    raise StorageConflictError(
                        f"Audit artifact already exists at '{object_path}'; overwrite denied."
                    )
                if status == 400:
                    resp_body = resp.read() if hasattr(resp, "read") else b""
                    if _is_supabase_duplicate_response(status, resp_body):
                        raise StorageConflictError(
                            f"Audit artifact already exists at '{object_path}'; overwrite denied."
                        )
                    raise StorageIntegrityError(f"Supabase upload rejected with HTTP {status}.")
                if status < 200 or status >= 300:
                    raise StorageIntegrityError(f"Supabase upload failed with HTTP {status}.")
        except StorageConflictError:
            raise
        except StorageIntegrityError:
            raise
        except urllib.error.HTTPError as ex:
            err_body = b""
            try:
                err_body = ex.read() if ex.fp is not None else b""
            except Exception:
                err_body = b""
            if _is_supabase_duplicate_response(ex.code, err_body):
                raise StorageConflictError(
                    f"Audit artifact already exists at '{object_path}'; overwrite denied."
                ) from ex
            raise StorageIntegrityError(f"Supabase upload rejected with HTTP {ex.code}.") from ex
        except urllib.error.URLError as ex:
            raise StorageIntegrityError("Supabase upload unreachable.") from ex

        # 2. Mandatory GET read-back SHA-256 verification
        get_req = urllib.request.Request(
            endpoint,
            method="GET",
            headers={
                "Authorization": f"Bearer {self._key}",
                "apikey": self._key,
            },
        )
        try:
            with self._urlopen(get_req, timeout=self._timeout) as resp:
                status = getattr(resp, "status", 0)
                if status < 200 or status >= 300:
                    raise StorageIntegrityError(
                        f"Supabase read-back verification failed with HTTP {status}."
                    )
                stored_bytes = resp.read()
        except StorageIntegrityError:
            raise
        except urllib.error.HTTPError as ex:
            raise StorageIntegrityError(
                f"Supabase read-back verification rejected with HTTP {ex.code}."
            ) from ex
        except urllib.error.URLError as ex:
            raise StorageIntegrityError("Supabase read-back verification unreachable.") from ex

        actual_sha = hashlib.sha256(stored_bytes).hexdigest()
        if actual_sha != expected_sha:
            raise StorageIntegrityError(
                f"Supabase read-back SHA-256 mismatch for '{object_path}': "
                f"expected {expected_sha}, got {actual_sha}."
            )

        return f"supabase://{self._bucket}/{object_path}#sha256={expected_sha}"

    def health_status(self) -> Dict[str, object]:
        return {
            "provider": "supabase_storage",
            "configured": self.is_configured,
            "bucket": self._bucket if self.is_configured else None,
            "read_back_verification": True,
            "immutable_create_only": True,
            "live_verified": False,
        }
