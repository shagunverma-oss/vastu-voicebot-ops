FROM python:3.11-slim
WORKDIR /srv
COPY pyproject.toml .
COPY app app
COPY config config
COPY alembic.ini .
COPY migrations migrations
RUN pip install --no-cache-dir .
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.web.main:app --host 0.0.0.0 --port 8000"]
