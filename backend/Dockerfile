FROM python:3.12-slim AS base
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PROPOSAL_APP_ROOT=/app
WORKDIR /app
COPY requirements.lock pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -r requirements.lock && pip install --no-deps .
COPY template_registry ./template_registry
COPY artifacts/certification ./artifacts/certification
COPY deploy ./deploy
RUN useradd --uid 10001 --create-home bdil && mkdir -p output runtime_plans && chown -R 10001:10001 /app
USER 10001
EXPOSE 8000

# Explicit offline verification target: no approved packages or provider keys implied.
FROM base AS offline-verification
ENV APPLICATION_PROVIDER=offline APPLICATION_ENABLE_STYLE_RAG=0
CMD ["python", "-m", "uvicorn", "proposal_ai_agent.api.app:app", "--host", "0.0.0.0", "--port", "8000"]

# Production retains the existing strict approved-package/session-secret admission.
FROM base AS production
CMD ["python", "deploy/entrypoint.py"]
