# ==============================================================================
# GridPulse — Scientific & Ingestion Engine (Hugging Face Docker Space Target)
# Build context: repository root (`docker build -f deploy/hf_space/Dockerfile .`)
#
# SECURITY & RUNTIME RULES:
# - Zero secrets embedded in image or layers. Inject runtime secrets via Space
#   Secrets ONLY (SCIENTIFIC_SERVICE_API_KEY, SUPABASE_*, etc.).
# - Runs strictly as non-root user (uid 1000).
# - Stateless container: do NOT store customer data on local ephemeral disk.
# - Binds to ${PORT:-7860} per Hugging Face Spaces Docker conventions.
# ==============================================================================

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=7860

RUN useradd --create-home --uid 1000 appuser

WORKDIR /app

COPY scientific/requirements-api.txt /app/scientific/requirements-api.txt
RUN pip install --no-cache-dir -r /app/scientific/requirements-api.txt

COPY --chown=appuser:appuser scientific /app/scientific
COPY --chown=appuser:appuser deploy/hf_space/entrypoint.py /app/entrypoint.py

USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os, urllib.request; port=os.environ.get('PORT','7860'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=3).read()" || exit 1

CMD ["python", "/app/entrypoint.py"]
