# syntax=docker/dockerfile:1
FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=${{ values.port }} \
    OTEL_SERVICE_NAME=${{ values.name }}

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src ./src

# Matches podSecurityContext.runAsUser in the chart: no root, read-only root fs.
RUN useradd --uid 65532 --no-create-home --shell /usr/sbin/nologin app
USER 65532

EXPOSE ${{ values.port }}
CMD ["python", "-u", "src/main.py"]
