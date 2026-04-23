FROM python:3.11-slim

# Prevent Python from writing .pyc files and buffer stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Upgrade pip and install dependencies first (maximises layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
 && pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY agents/ ./agents/
COPY server/ ./server/
COPY sources/ ./sources/

# Create a non-root user and switch to it for security
RUN adduser --disabled-password --gecos "" appuser \
 && chown -R appuser /app
USER appuser

ENV PORT=8080

CMD ["sh", "-c", "uvicorn server.main:app --host 0.0.0.0 --port ${PORT}"]
