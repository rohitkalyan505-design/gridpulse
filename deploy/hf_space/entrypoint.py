"""
Stateless ASGI entrypoint for Hugging Face Docker Space deployment (Stage 9 Remediated).
- Fails closed at startup if SCIENTIFIC_SERVICE_API_KEY is missing or weak.
- Attaches PostgreSQL/PostgREST-backed ApiKeyLookupProtocol and atomic
  IdempotencyStoreProtocol whenever SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY
  are configured (zero third-party DB driver install required).
- Logs clearly when DB credentials are absent (live /v1/ingest fails closed 503).
"""

import os
import sys

from scientific.api.ingest import (
    SupabasePostgrestApiKeyStore,
    SupabasePostgrestIdempotencyStore,
)
from scientific.api.service import create_fastapi_app


def build_app():
    api_key = os.environ.get("SCIENTIFIC_SERVICE_API_KEY", "")
    if len(api_key) < 16 or "placeholder" in api_key.lower():
        print(
            "FATAL: SCIENTIFIC_SERVICE_API_KEY must be set via Space Secrets (min 16 chars).",
            file=sys.stderr,
        )
        sys.exit(1)

    key_store = SupabasePostgrestApiKeyStore()
    idempotency_store = SupabasePostgrestIdempotencyStore()
    ingest_pepper = os.environ.get("GRIDPULSE_INGEST_KEY_PEPPER", "")
    if "placeholder" in ingest_pepper.lower():
        ingest_pepper = ""

    if key_store.configured and idempotency_store.configured:
        return create_fastapi_app(
            service_api_key=api_key,
            ingest_key_store=key_store,
            ingest_idempotency_store=idempotency_store,
            ingest_key_pepper=ingest_pepper,
        )

    print(
        "WARN: SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY not configured; "
        "POST /v1/ingest will fail closed with 503 INGEST_KEY_STORE_NOT_CONFIGURED.",
        file=sys.stderr,
    )
    return create_fastapi_app(service_api_key=api_key)


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "7860"))
    uvicorn.run(build_app(), host="0.0.0.0", port=port, log_level="info")
