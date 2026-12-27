FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Make the single-process entrypoint executable (wait → init → gunicorn).
RUN chmod +x /app/docker-entrypoint.sh

ENV PYTHONPATH=/app/backend

EXPOSE 5000

# Entrypoint runs DB readiness + schema init once, then starts Gunicorn.
# This keeps schema DDL out of the Gunicorn worker import path.
CMD ["/app/docker-entrypoint.sh"]
