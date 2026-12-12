FROM python:3.10-slim

WORKDIR /app

# Install Obscura (headless browser for web search)
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates && \
    curl -sL https://github.com/h4ckf0r0day/obscura/releases/download/v0.2.9/obscura-x86_64-linux.tar.gz -o /tmp/obscura.tar.gz && \
    mkdir -p /tmp/obscura && \
    tar xzf /tmp/obscura.tar.gz -C /tmp/obscura && \
    find /tmp/obscura -name "obscura" -type f -executable -exec cp {} /usr/local/bin/obscura \; && \
    chmod +x /usr/local/bin/obscura && \
    rm -rf /tmp/obscura /tmp/obscura.tar.gz && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# Install dependencies (build context is repo root, even with rootDir: backend)
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application
COPY backend/ .

# Expose port
EXPOSE 8000

# Run FastAPI
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
