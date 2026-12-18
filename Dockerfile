FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY migrations ./migrations
COPY scripts ./scripts
COPY fixtures ./fixtures

RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000
# Migrations are a separate, explicit step (`python -m app.migrate`). They never run
# automatically on boot, so a crash-looping release cannot keep re-running DDL.
CMD ["sh", "-c", "uvicorn --factory app.main:app_factory --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --no-access-log"]
