FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py agents.py ./
COPY templates ./templates
COPY static ./static
RUN useradd -m appuser
USER appuser
CMD exec gunicorn --bind :$PORT --workers 2 --threads 4 --timeout 60 app:app
