FROM python:3.12-slim
WORKDIR /app
# GnuCOBOL provides cobc so the EOD batch (LIL-FR-31) compiles and
# runs the real COBOL program in this image. Without it the app
# falls back to a clearly labelled Python simulation of the same
# file contract - COBOL execution is never faked (ADR 0007).
RUN apt-get update \
 && apt-get install -y --no-install-recommends gnucobol \
 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY cobol ./cobol
ENV PYTHONPATH=/app/src PORT=8080 LILIUM_COBOL_SOURCE=/app/cobol/lileod01.cbl
EXPOSE 8080
CMD ["gunicorn","-b","0.0.0.0:8080","-w","1","--threads","4","lilium_bank.app:app"]
