FROM python:3.14-slim
LABEL org.opencontainers.image.title="plugwatt collector" org.opencontainers.image.licenses="MIT"
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY collector.py .
ENTRYPOINT ["python", "collector.py"]
CMD ["run"]
