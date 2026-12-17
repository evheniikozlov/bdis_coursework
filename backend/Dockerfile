FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY backend/ backend/
COPY data_generation/ data_generation/

ENV PYTHONPATH=/app/backend
# Конфіг логування (dictConfig) і каталог файлових логів (RotatingFileHandler)
ENV LOG_CONFIG=backend/logging.yaml \
    LOG_DIR=/app/logs
RUN mkdir -p /app/logs

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
