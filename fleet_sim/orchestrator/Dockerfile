# Orchestrator API. Build context is the repository root, so the shared, MetaDrive-free
# modules of the worker package (job, generators, store) can be reused here.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY orchestrator/requirements.txt .
RUN pip install -r requirements.txt

COPY worker/src/iseauto_sim/__init__.py worker/src/iseauto_sim/job.py worker/src/iseauto_sim/outcome.py \
     worker/src/iseauto_sim/generators.py worker/src/iseauto_sim/store.py /app/iseauto_sim/
COPY orchestrator/orchestrator /app/orchestrator
COPY orchestrator/tests /app/tests
COPY campaigns/*.json /app/campaigns/
ENV PYTHONPATH=/app

EXPOSE 8000
CMD ["uvicorn", "orchestrator.api:app", "--host", "0.0.0.0", "--port", "8000"]
