# Simulation worker: headless MetaDrive + iseAuto shuttle.
# MetaDrive requires Python < 3.12 and is not on PyPI in 0.4.x, so it is installed from a pinned git tag.
FROM python:3.11-slim

ARG METADRIVE_REF=MetaDrive-0.4.3

# One simulation = one core: parallelism comes from running many worker processes, so numpy's
# BLAS thread pools are pinned to a single thread to avoid oversubscribing the CPU.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends git libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch ${METADRIVE_REF} https://github.com/metadriverse/metadrive.git /opt/metadrive \
 && pip install -e /opt/metadrive \
 && python -m metadrive.pull_asset

RUN pip install pytest==8.3.3 "psycopg[binary]==3.2.3"

# 3D model of the shuttle (only needed when rendering, harmless headless).
COPY assets/iseauto /opt/metadrive/metadrive/assets/models/iseauto

WORKDIR /app
COPY src/ /app/
COPY tests/ /app/tests/
ENV PYTHONPATH=/app

ENTRYPOINT ["python", "-m", "iseauto_sim.cli"]
