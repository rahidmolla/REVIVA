FROM python:3.12-slim

WORKDIR /app
COPY backend/requirements.lock /app/backend/requirements.lock
RUN pip install --no-cache-dir -r /app/backend/requirements.lock
COPY . /app

ENV REVIVA_DB_PATH=/app/data/reviva.db
RUN mkdir -p /app/data
EXPOSE 8000
CMD ["uvicorn", "backend.app:app", "--host", "0.0.0.0", "--port", "8000"]
