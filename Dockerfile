FROM python:3.12-slim

# Prevent Python from writing .pyc files and buffer stdout/stderr
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libsndfile1 \
    libgl1 \
    libglib2.0-0 \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy dependency definition and install Python packages
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application source code and offline AI models
COPY app/ ./app/
COPY alembic/ ./alembic/
COPY alembic.ini run.sh ./

# Set up offline U2Net directory and pre-download the model if not present locally
RUN mkdir -p /root/.u2net && cp /app/app/models/*.onnx /root/.u2net/ 2>/dev/null || python -c "from rembg import new_session; new_session('u2net')"

# Create volume directories for media storage
RUN mkdir -p uploads exports

EXPOSE 8000

# Apply database migrations, then start the API.
CMD ["sh", "-c", "python -m app.migrate && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
