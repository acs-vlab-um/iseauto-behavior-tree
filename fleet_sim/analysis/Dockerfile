# Statistical analysis of the stored results (no MetaDrive needed).
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
RUN pip install numpy==2.1.3 pandas==2.2.3 scipy==1.14.1 statsmodels==0.14.4 matplotlib==3.9.2 \
    "psycopg[binary]==3.2.3"
WORKDIR /analysis
ENTRYPOINT ["python", "/analysis/analyze.py"]
