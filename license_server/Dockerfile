FROM python:3.12-slim

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH="/app:/app/license_server"

# Install dependencies (handles both root context and license_server subfolder context)
COPY requirements.txt* license_server/requirements.txt* ./
RUN if [ -f requirements.txt ]; then \
      pip install --no-cache-dir -r requirements.txt; \
    elif [ -f license_server/requirements.txt ]; then \
      pip install --no-cache-dir -r license_server/requirements.txt; \
    fi

# Copy application files
COPY . ./source_temp/

# Standardize directory structure so both `app:app` and `license_server.app:app` resolve
RUN if [ -d "./source_temp/license_server" ]; then \
      cp -r ./source_temp/license_server/* /app/ && \
      mkdir -p /app/license_server && cp -r ./source_temp/license_server/* /app/license_server/; \
    else \
      cp -r ./source_temp/* /app/ && \
      mkdir -p /app/license_server && cp -r ./source_temp/* /app/license_server/; \
    fi && rm -rf ./source_temp

ENV PORT=8787
EXPOSE 8787

CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8787}"]
