FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DATA_DIR=/app/data
WORKDIR /app

COPY pyproject.toml README.md ./
COPY core ./core
COPY ontology ./ontology
COPY memory ./memory
COPY knowledge_graph ./knowledge_graph
COPY domains ./domains
COPY connectors ./connectors
COPY ingest ./ingest
COPY workflow ./workflow
COPY api ./api
COPY demo ./demo
COPY examples ./examples

RUN pip install ".[azure,gcp]" && useradd --create-home appuser && mkdir -p /app/data && chown -R appuser /app
USER appuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
