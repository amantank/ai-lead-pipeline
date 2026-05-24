FROM python:3.12-slim

WORKDIR /app

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Copy and install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Create data directory
RUN mkdir -p /app/data

# Expose dashboard port
EXPOSE 3000

# Run the FastAPI dashboard server
CMD ["uvicorn", "dashboard.api.server:app", "--host", "0.0.0.0", "--port", "3000", "--reload"]
