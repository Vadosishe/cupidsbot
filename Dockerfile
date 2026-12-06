FROM python:3.11-slim

WORKDIR /app

# Install system dependencies (for building psycopg2 if needed, though we use binary)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    libcairo2 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf-2.0-0 \
    shared-mime-info \
    && rm -rf /var/lib/apt/lists/*

# Copy and install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source code
COPY app/ app/

# Expose admin panel port
EXPOSE 8000

# Run the app
CMD ["python", "-m", "app.main"]
