# Note: not built locally (Docker was not installed on the dev machine). CI runs the test suite natively.
FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && python -m playwright install --with-deps chromium

COPY . .
# Personal data (profile, resume, database, sessions) is mounted at runtime, never baked in: see .dockerignore.
ENV INTERNPILOT_DASHBOARD_HOST=0.0.0.0 \
    PYTHONUNBUFFERED=1
EXPOSE 8765
VOLUME ["/app/data"]
CMD ["python", "main.py", "--autonomous"]
