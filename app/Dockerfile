FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Unprivileged user: if someone gets into the container, they are not root
RUN useradd --create-home pulso
USER pulso

EXPOSE 8000
# Apply migrations, then start the API (requests are logged by our own middleware, in JSON)
CMD ["sh", "-c", "alembic upgrade head && uvicorn api.main:app --host 0.0.0.0 --port 8000 --no-access-log"]
