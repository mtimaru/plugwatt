FROM python:3.14-slim
LABEL org.opencontainers.image.title="plugwatt collector" org.opencontainers.image.licenses="MIT"
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
# Every package is pinned with a checksum (see tools/lock.sh): pip refuses anything else.
COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY collector.py .
USER 65534:65534
ENTRYPOINT ["python", "collector.py"]
CMD ["run"]
